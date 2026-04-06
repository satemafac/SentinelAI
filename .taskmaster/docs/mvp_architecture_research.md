# Research Query: Research the highest-risk architecture decisions for the Sentinel QA MVP defined in the PRD. Focus on: 1) how to provide a live browser view from Playwright to a Next.js frontend in an MVP, 2) how to structure discovery artifacts and site-map markdown for reliable planning, 3) how to model run state, step state, logs, screenshots, and intervention events in FastAPI/Postgres/WebSockets, and 4) what minimal vertical slice should ship first to reduce implementation risk. Recommend concrete implementation choices and note tradeoffs relevant to this PRD.

**Detail Level:** high
**Context Size:** 14611 characters
**Timestamp:** 2026-03-11T23:23:06.524Z

## Results

# Highest-Risk Architecture Decisions for Sentinel QA MVP

The Sentinel QA MVP's highest-risk architecture decisions center on **live browser streaming from Playwright to Next.js**, **structured site map generation for AI planning reliability**, **real-time state modeling in FastAPI/Postgres/WebSockets**, and **prioritizing a minimal vertical slice** to de-risk implementation. These risks stem from tight coupling between browser automation (Task 10), live frontend viewing (Task 11), data persistence (Task 2), and discovery artifacts (Task 8), all while adhering to the PRD's discovery-first architecture.

## 1. Live Browser View from Playwright to Next.js Frontend (Highest Risk)

**Core Risk**: Playwright browsers cannot be directly embedded via iframe into Next.js due to security restrictions (CSP, same-origin policy) and Playwright's WebSocket-based architecture. Naive `headless=False` launches visible browsers server-side but doesn't stream to clients.[1]

### Recommended Implementation: Browser Proxy + MJPEG Streaming
Use a **FastAPI proxy endpoint** (`/api/run/{id}/browser`) that proxies Playwright's browser CDP (Chrome DevTools Protocol) via `playwright.chromium.launch(server_side=True)` and streams screenshots as MJPEG over HTTP. This avoids iframe security issues.

**Concrete Code Choices** (Task 10 + Task 11):

**backend/browser/playwright_runner.py**:
```python
import asyncio
from playwright.async_api import async_playwright
from fastapi import FastAPI, Response
from fastapi.responses import StreamingResponse
import io
from PIL import Image
import base64

app = FastAPI()

async def stream_browser(run_id: str):
    playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(headless=False, args=['--disable-web-security'])
    context = await browser.new_context()
    page = await context.new_page()
    
    while True:  # Stream loop
        screenshot = await page.screenshot(full_page=True)
        img = Image.open(io.BytesIO(screenshot))
        # Convert to JPEG bytes for MJPEG stream
        img_byte_arr = io.BytesIO()
        img.save(img_byte_arr, format='JPEG', quality=70)
        img_byte_arr = img_byte_arr.getvalue()
        
        yield (b'--frame\r\n'
               b'Content-Type: image/jpeg\r\n\r\n' + img_byte_arr + b'\r\n')
        await asyncio.sleep(0.1)  # 10 FPS

@app.get("/api/run/{run_id}/browser")
async def browser_stream(run_id: str):
    return StreamingResponse(stream_browser(run_id), 
                           media_type='multipart/x-mixed-replace; boundary=frame')
```

**frontend/app/run/[id]/page.tsx** (Task 11):
```tsx
'use client';
import { useEffect, useRef } from 'react';

export default function RunConsole({ params }: { params: { id: string } }) {
  const videoRef = useRef<HTMLVideoElement>(null);
  
  useEffect(() => {
    if (videoRef.current) {
      videoRef.current.src = `/api/run/${params.id}/browser`;
      videoRef.current.play();
    }
  }, [params.id]);

  return (
    <div className="h-screen grid grid-rows-[1fr_auto_auto] gap-4 p-4">
      {/* Browser View */}
      <video ref={videoRef} className="w-full h-full border rounded-lg" autoPlay muted />
      
      {/* Agent Log - WebSocket below */}
      <div id="logs" className="bg-gray-900 p-4 rounded-lg h-32 overflow-auto" />
      
      {/* Intervention Input */}
      <input id="intervention" className="w-full p-2 border rounded" placeholder="Send command..." />
    </div>
  );
}
```

**Tradeoffs**:
| Approach | Pros | Cons | Risk Level |
|----------|------|------|------------|
| **MJPEG Streaming (Recommended)** | Works cross-browser, low latency (~100ms), no iframe issues | CPU-intensive (10FPS screenshots), no interaction | **Medium** |
| Playwright Remote Browser | Full CDP control, user interaction possible | Complex setup (playwright-remote), port management | **High** |
| VNC Proxy (novnc) | Full remote desktop, interaction | High bandwidth, security risks | **High** |
| Screenshot Polling | Simple fallback | High latency, no smooth video | **Low** |

**Pitfall**: Browser crashes kill streams. Implement `try/except` with browser restart and run status update in `runs` table (Task 12).

## 2. Site Map Markdown Structure for Reliable Planning (Task 8)

**Core Risk**: LLM planning (Task 9) fails without structured, parseable site maps. PRD requires `site_maps/{domain}/site_map.md + page files`, but unstructured markdown leads to hallucinated steps.

### Recommended Structure: YAML-Frontmatter + Structured Sections
Generate **parseable markdown** with YAML frontmatter for machine-readable metadata, matching PRD exactly.

**backend/agents/site_map_generator.py**:
```python
import os
from pathlib import Path
from typing import Dict, List

def generate_site_map(discovery_data: Dict, domain: str) -> None:
    site_maps_dir = Path("backend/site_maps") / domain
    site_maps_dir.mkdir(parents=True, exist_ok=True)
    
    # Main site_map.md with YAML frontmatter
    site_map_content = f"""---
domain: {domain}
navigation: {discovery_data['nav_links']}
key_pages: {discovery_data['pages']}
forms: {discovery_data['forms']}
flows: {discovery_data['flows']}
---

# Site Map: {domain}

## Primary Navigation
- {', '.join(discovery_data['nav_links'])}

## Key Pages
{discovery_data['pages']}

## Forms
{discovery_data['forms']}
"""
    
    (site_maps_dir / "site_map.md").write_text(site_map_content)
    
    # Individual page files
    for page in discovery_data['pages']:
        (site_maps_dir / f"{page['slug']}.md").write_text(f"""---
url: {page['url']}
title: {page['title']}
forms: {page.get('forms', [])}
---""")
```

**Example Output** (`site_maps/example.com/site_map.md`):
```markdown
---
domain: example.com
navigation: ['Home', 'Pricing', 'Login', 'Signup']
key_pages: [{'url': '/', 'title': 'Homepage'}, {'url': '/signup', 'title': 'Signup'}]
forms: [{'page': '/signup', 'fields': ['email', 'password']}]
flows: [['Home -> Signup -> Dashboard']]
---

# Site Map: example.com
## Primary Navigation
- Home, Pricing, Login, Signup
...
```

**Tradeoffs**:
- **YAML Frontmatter**: LLM can `json.loads(yaml.load())` for structured planning (Task 9)[PRD Section 12]
- **Pure Markdown**: Human-readable but LLM parsing unreliable
- **JSON Only**: Loses PRD's documentation goal

**Validation**: Post-generation, parse YAML and assert required keys exist (Task 8 test strategy).

## 3. Run State, Steps, Logs, Screenshots, Interventions (Tasks 2,3,12)

**Core Risk**: Real-time consistency between Postgres, WebSockets, and Playwright state. PRD schema lacks `logs`, `interventions`, `plan_json`.

### Recommended Schema + WebSocket Pattern
**Extend PRD schema** (Task 2):

```sql
-- Add to steps table
ALTER TABLE steps ADD COLUMN logs TEXT[];
ALTER TABLE steps ADD COLUMN intervention_events JSONB[];

-- New tables
CREATE TABLE run_logs (
    id SERIAL PRIMARY KEY,
    run_id INTEGER REFERENCES runs(id),
    timestamp TIMESTAMP,
    level VARCHAR(10),  -- info, error, debug
    message TEXT,
    step_id INTEGER REFERENCES steps(id)
);

CREATE TABLE interventions (
    id SERIAL PRIMARY KEY,
    run_id INTEGER REFERENCES runs(id),
    timestamp TIMESTAMP,
    user_command TEXT,
    applied BOOLEAN DEFAULT FALSE
);
```

**FastAPI WebSocket** (Task 3, `backend/api/runs.py`):
```python
from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
import json
from typing import Dict, List

class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[str, List[WebSocket]] = {}
    
    async def connect(self, websocket: WebSocket, run_id: str):
        await websocket.accept()
        if run_id not in self.active_connections:
            self.active_connections[run_id] = []
        self.active_connections[run_id].append(websocket)
    
    async def broadcast(self, run_id: str, message: dict):
        for connection in self.active_connections.get(run_id, []):
            await connection.send_json(message)

manager = ConnectionManager()

@app.websocket("/ws/{run_id}")
async def websocket_endpoint(websocket: WebSocket, run_id: str, db: Session = Depends(get_db)):
    await manager.connect(websocket, run_id)
    try:
        while True:
            # Handle interventions
            data = await websocket.receive_json()
            if data.get('type') == 'intervention':
                intervention = Interventions(run_id=int(run_id), user_command=data['command'])
                db.add(intervention)
                db.commit()
                # Trigger Playwright to adapt
                await manager.broadcast(run_id, {"type": "intervention_applied", "command": data['command']})
    except WebSocketDisconnect:
        manager.active_connections[run_id].remove(websocket)
```

**Playwright Integration** (Task 10):
```python
async def run_steps(plan, run_id: str, manager: ConnectionManager, db: Session):
    for step in plan['steps']:
        # Execute step...
        await manager.broadcast(run_id, {
            "type": "step_update",
            "step_id": step_id,
            "status": "running",
            "log": f"Executing: {step['description']}"
        })
        # Save log, screenshot_url to DB
        await manager.broadcast(run_id, {
            "type": "screenshot",
            "url": f"/screenshots/{run_id}/{step_id}.png"
        })
```

**State Flow**:
```
Playwright Action → DB Insert (logs/steps) → WebSocket Broadcast → Next.js Update
User Intervention → DB Insert → Playwright Queue → State Sync
```

## 4. Minimal Vertical Slice to Ship First (Risk Reduction)

**Core Risk**: Full PRD implementation (Features 1-8) has 12+ task dependencies. Parallel work creates integration hell.

### Recommended MVP Slice: "Manual Run Viewer"
**Ship this first** (Week 1 goal):
1. **Task 1-3**: Folder structure, Postgres, FastAPI + WS
2. **Task 10**: Playwright runner with manual `page.goto('example.com')`
3. **Task 11**: Live console with MJPEG + logs
4. **Hardcode mission**: `example.com`, goal="Navigate homepage"

**Why this de-risks**:
- Validates **live browser streaming** (60% of frontend value)
- Tests **WebSocket + DB sync** end-to-end
- Unblocks AI features (Tasks 8-9) with working viewer
- Demo-ready: "Watch AI test live" without discovery/planning

**Success Criteria**: User visits `/run/1`, sees live browser on example.com, sends "goto /about", sees navigation + logs.

**Timeline**:
```
Week 1: Tasks 1-3,10,11 → Live browser demo
Week 2: Tasks 7-8 → Site maps  
Week 3: Tasks 9,12 → Full AI flow
```

## Summary of Risk Mitigations

| Risk Area | Mitigation | Tasks Impacted | Confidence |
|-----------|------------|----------------|------------|
| Live Browser | MJPEG proxy streaming | 10,11 | **High** |
| Site Maps | YAML-structured MD | 8,9 | **High** |
| Real-time State | WS + Postgres triggers | 2,3,12 | **Medium** |
| Integration | Manual vertical slice | All | **High** |

**Next Action**: Implement Tasks 1-3 + manual Playwright runner by EOW1. This validates the riskiest path (browser → frontend) before AI complexity.

## 5. Persistence Lane Chosen During Build

To minimize setup friction while keeping the architecture production-shaped:

- **Canonical schema path**: Alembic migrations + SQLAlchemy models.
- **Low-friction local default**: SQLite if `SENTINEL_DATABASE_URL` is not set.
- **Production-intended path**: Postgres via Docker Compose using `postgresql+psycopg`.
- **Why this matters**: the app can boot and persist runs immediately for local iteration, but the schema still evolves through migrations instead of ad hoc table creation.

This supports the product requirement that users should not need deep setup knowledge just to see value. One command should be enough to boot the stack locally, while teams that need Postgres can opt into it without rewriting application code.

## 6. Planner Lane Chosen During Build

To keep planning usable before external model wiring is guaranteed:

- **Primary interface**: provider-agnostic planner service with a stable run-level API.
- **Default behavior**: heuristic planning from `site_map.md` frontmatter and markdown.
- **External paths**: optional `openai` and `anthropic` providers behind the same planner interface.
- **Storage model**: generated plan is saved on the `runs` record, not only returned over HTTP.

This keeps the mental model simple:

1. Discover the site.
2. Generate a plan for a run.
3. Execute that run against stored steps.

The heuristic fallback removes provider setup as a blocker while preserving a clean upgrade path to real LLM-backed planning.

## 7. Execution Lane Chosen During Build

To replace the hardcoded demo flow without adding more user decisions:

- **Primary executor**: `PlaywrightPlanRunner` runs structured browser steps from the stored run plan.
- **Streaming model**: a periodic screenshot loop keeps the MJPEG browser view fresh even while the agent is waiting, observing, or paused between steps.
- **Plan resolution order**: use a stored plan first, generate from the site map if available second, and fall back to a lightweight exploration plan last.
- **Persistence contract**: step rows are seeded as `pending`, then updated through `running`, `completed`, `failed`, or `stopped` while screenshots and logs keep accumulating on the same run.

This matters for cognitive friction minimization because the operator still sees one obvious path: start the run and watch it work. The system absorbs the branching logic internally instead of forcing the user to choose between "demo", "planned", or "fallback" execution modes.

## 8. Orchestration Lane Chosen During Build

To make the real run path match the product promise without adding more buttons or setup steps:

- **Mission start behavior**: mission launch now goes through a run orchestrator instead of calling browser execution directly.
- **Phase order**: discovery runs first, site-map artifacts are written, the planner stores a run-level plan, and only then does the browser executor start.
- **Live console continuity**: the same in-memory run manager still owns snapshots, frames, logs, and interventions, so the frontend does not need a second mental model for orchestrated runs.
- **Summary/read APIs**: runs now expose summary and log endpoints, which keeps future report screens simple and read-only instead of reconstructing state client-side.
- **Storage default**: screenshots still save locally by default; S3-compatible upload is opt-in via env so local development does not require bucket setup.

This keeps the primary user action unchanged:

1. Start the mission.
2. Watch discovery and planning happen in the same live console.
3. Intervene only if needed.
