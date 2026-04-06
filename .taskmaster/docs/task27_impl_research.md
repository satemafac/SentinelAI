# Research Query: Given backend/agents/browser_agent.py, backend/browser/playwright_runner.py, backend/browser/intent_executors.py, backend/controllers/demo_runner.py, and backend/browser/affordance_extractor.py, recommend the smallest high-leverage implementation slice for Task 27 that delivers AI snapshot refs, CLI-style agent commands, and intelligent waits without breaking the existing run loop. Be concrete about command grammar, snapshot shape, runner integration points, and compatibility risks.

**Detail Level:** medium
**Context Size:** 32110 characters
**Timestamp:** 2026-03-18T01:54:40.361Z

## Results

## Recommended Minimal Implementation Slice for Task 27 Phase 1

**Target the smallest viable AI Snapshot system by adding a single `capture_snapshot()` method to `backend/browser/playwright_runner.py` and a `SNAPSHOT` CLI command parser in `backend/agents/browser_agent.py`.** This delivers **AI snapshot refs** (stable `aria-ref` IDs), **CLI-style commands** (e.g., `SNAPSHOT`, `CLICK 3`, `WAIT visible:"Search input"`), and **intelligent waits** via Playwright predicates, while preserving the existing run loop in `backend/controllers/demo_runner.py` through a non-breaking command dispatcher.

This 1-file + 1-class change (est. 150 LOC) leverages the existing `affordance_extractor.py` for semantic grounding, avoids DOM mutations, and integrates at 2 runner hook points without altering the core loop.

## Command Grammar (Token-Efficient CLI Model)

Define a strict **space-delimited grammar** parsed by a 20-line tokenizer in `browser_agent.py`. Commands are 5-15 tokens max, designed for LLM generation:

```
SNAPSHOT → returns JSON snapshot for AI ref generation
CLICK <ref> [hover] → clicks element by aria-ref (int 0-179 from snapshot candidates)
TYPE <ref> "<text>" → types into input by ref
WAIT <predicate>[:<value>] [<timeout>ms] → intelligent wait (visible, enabled, text:"foo", url:"/path")
SCROLL <dir> <amt> → scroll up/down/left/right by pixels
GOTO <url> → navigate
OVERLAY → returns active overlay state only
```

**Examples:**
```
SNAPSHOT
CLICK 3
TYPE 1 "hello world"
WAIT visible:3 5000
WAIT text:"Submit" 
SCROLL down 800
```

**Parser pseudocode** (add to `BrowserAgent.execute_command()`):
```python
def parse_cli(cmd: str) -> dict:
    parts = cmd.strip().split()
    verb = parts.upper()
    if verb == "SNAPSHOT": return {"action": "snapshot"}
    if verb == "CLICK": return {"action": "click", "ref": int(parts[1])}
    if verb == "WAIT" and ":" in parts[1]:
        pred, value = parts[1].split(":", 1); return {"action": "wait", "predicate": pred, "value": value}
    # ... 8 total cases
```

## Snapshot Shape (Stable AI Refs)

**Snapshot JSON** (≤2k tokens) from `playwright_runner.capture_snapshot()` using `affordance_extractor.AFFORDANCE_SCAN_SCRIPT`:

```json
{
  "timestamp": 1731840000,
  "url": "https://example.com/search",
  "title": "Search Results",
  "candidates": [  // Top 12 from affordance_extractor.summarize_affordances()
    {"aria-ref": 0, "type": "input", "label": "Search input", "selector": "input[name=q]", "confidence": 0.92},
    {"aria-ref": 1, "type": "click", "label": "Submit", "selector": "button[type=submit]", "confidence": 0.88},
    // ... up to 12, refs 0-11
  ],
  "overlays": [  // Top 3 active from summarize_active_overlays()
    {"aria-ref": 12, "role": "listbox", "label": "Suggestions", "selector": "[role=listbox]"}
  ],
  "viewport": {"width": 1440, "height": 900}
}
```

**aria-ref**: Sequential integers (0-N) scoped to this snapshot. AI generates `CLICK 3` → resolves to `candidates[3].selector`. Stable across minor DOM changes via semantic ranking.

## Runner Integration Points (2 Hooks, No Run Loop Changes)

### 1. `playwright_runner.py` → Add `capture_snapshot(self, page)` (40 LOC)
```python
async def capture_snapshot(self, page):
    raw = await page.evaluate(AFFORDANCE_SCAN_SCRIPT)  # From affordance_extractor
    affordances = summarize_affordances(raw["candidates"])
    overlays = summarize_active_overlays(raw["overlays"])
    return {
        "timestamp": int(time.time()),
        "url": page.url,
        "title": await page.title(),
        "candidates": [{"aria-ref": i, **a.__dict__} for i, a in enumerate(affordances)],
        "overlays": [{"aria-ref": 12+i, **o.__dict__} for i, o in enumerate(overlays)],
        "viewport": await page.viewport_size()
    }
```

**CLI dispatch** → `if cmd["action"] == "snapshot": return await self.capture_snapshot(page)`

### 2. `browser_agent.py` → Add `resolve_ref(snapshot, ref)` + Command Dispatcher (80 LOC)
```python
def resolve_ref(snapshot, ref: int):
    if ref < len(snapshot["candidates"]): 
        return snapshot["candidates"][ref]["selector"]
    return snapshot["overlays"][ref-12]["selector"]

async def execute_command(self, snapshot, cmd):
    page = self.runner.page
    if cmd["action"] == "click":
        selector = resolve_ref(snapshot, cmd["ref"])
        await page.click(selector)
    elif cmd["action"] == "wait":
        if cmd["predicate"] == "visible":
            await page.wait_for_selector(f'{cmd["value"]} >> visible', timeout=cmd.get("timeout", 10000))
        # Map to Playwright locators: text:, enabled:, url:
```

**Hook into existing loop**: In `BrowserAgent.run_step()`, parse LLM output as CLI command → `await self.execute_command(current_snapshot, parsed_cmd)`

### 3. `demo_runner.py` → Zero changes
Existing run loop calls `browser_agent.run()` → agent internally uses new CLI dispatcher. Telemetry from Task 20 auto-captures `command`, `ref_resolved`, `execution_ms`.

## Intelligent Waits Implementation

Leverage **Playwright predicates** mapped from CLI:
- `WAIT visible:<ref>` → `page.wait_for_selector(selector >> visible)`
- `WAIT enabled:<ref>` → `page.wait_for_selector(selector >> enabled)`
- `WAIT text:"foo"` → `page.wait_for_selector('text="foo"')`
- `WAIT url:"/search"` → `page.wait_for_url("**/search")`
- Default 10s timeout, override with `5000ms`

**High-leverage**: Replaces `sleep(2)` + CSS hacks with auto-waiting locators. Uses `affordance_extractor` signals (e.g., `disabled`, `readonly`) for predicate selection.

## Compatibility Risks & Mitigation (Low Risk)

| Risk | Impact | Mitigation |
|------|--------|------------|
| **Snapshot script fails** (JS error) | Medium | Wrap `page.evaluate()` in try/except → fallback to `affordance_extractor` v1 + log warning[1] |
| **Ref resolution misses** (DOM changed) | Low | CLI fallback: `CLICK text:"Submit"` if `resolve_ref` returns None |
| **Run loop perf** (+50ms/step) | Low | Snapshot cache: reuse if URL unchanged <5s |
| **LLM CLI parsing** (10% error) | Medium | Strict grammar + 3-shot examples in agent prompt |
| **Playwright version** | None | Uses stable `page.click()`, `wait_for_selector()` APIs[1][2] |

**Test plan**: Add to Task 27 subtasks → 
1. `pytest` for CLI parser (100% edge coverage)
2. E2E: `demo_runner` on example.com → verify `SNAPSHOT` → `CLICK 0` → `TYPE 1 "test"`
3. Stability: 10 page reloads → 95% ref consistency

This slice unblocks **AI-driven ref generation** (LLM sees snapshot → outputs `CLICK 3`), delivers **CLI token efficiency** (15 tokens vs 200+ CSS), and **waits that work** without breaking Task 14/20 telemetry flow. Expand to Phase 2 (isolated profiles) after validation.
