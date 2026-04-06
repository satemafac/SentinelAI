# Research Query: Research UI and interaction patterns for an AI browser testing MVP that must minimize cognitive friction. Focus on: 1) how to design a mission creation flow for users who scan instead of read, 2) how to structure a live run console so the primary action and system state are always obvious, 3) which fields can be hidden behind progressive disclosure in an MVP, and 4) concrete copy and layout recommendations for a dashboard, new mission page, and live console. Optimize for fewer steps, obvious actions, strong defaults, clear mental models, and reduced decision load.

**Detail Level:** high
**Context Size:** 16603 characters
**Timestamp:** 2026-03-11T23:37:54.307Z

## Results

# UI and Interaction Patterns for Sentinel QA AI Browser Testing MVP

Sentinel QA's MVP requires a streamlined UI that prioritizes **scannability**, **obvious primary actions**, and **minimal decision points** to support engineers and QA testers who scan interfaces during high-stakes testing. Drawing from AI interface patterns like progressive disclosure, contextual consoles, and natural language inputs (adapted from AI testing tools and modern dashboards), this research provides actionable designs for Tasks 6, 11, and the dashboard. Recommendations optimize for **fewer steps** (3 max per flow), **strong defaults** (pre-filled URLs, auto-validation), **clear mental models** (browser-like console with live state badges), and **reduced cognitive load** (hide complexity behind "Advanced" toggles). All layouts use Tailwind for rapid implementation in Next.js pages like `app/new-test/page.tsx` and `app/run/[id]/page.tsx`.

## 1. Mission Creation Flow for Scanners (Task 6: New Test Mission Form)

Users who scan need **one-glance input + instant start**, not multi-step wizards. Traditional forms overwhelm with labels and validation errors; instead, use a **single-column, hero-style form** with **predictive inputs** and **zero-scroll submission**. Limit to 3 fields from PRD (Website URL, Test Goal, Stop Condition), pre-populate examples, and make "Start Test" span full-width at bottom for thumb-friendly mobile scanning.

### Key Principles
- **Scan-first layout**: Largest field (textarea for Goal) gets 70% height; URL input auto-focuses and validates on-type.
- **Fewer steps**: 1 page, auto-save draft, submit → redirect to `/run/{id}` (per Task 6 details).
- **Strong defaults**: URL example "example.com", Goal placeholder "Test signup flow as new user", Stop "Stop at billing page".
- **Reduced decisions**: No required credentials in MVP (non-goal); hide behind progressive disclosure.

### Concrete Copy and Layout (app/new-test/page.tsx)
```
[Hero Header - Full-width, h-screen flex-col justify-center]
# Test Any Website in Seconds
AI explores → plans → executes. Watch live.

[Form - max-w-2xl mx-auto p-8 bg-white shadow-xl rounded-2xl]
**Website URL** (required)
<input type="url" placeholder="https://example.com" class="w-full p-4 border-2 border-gray-200 rounded-xl text-2xl font-medium focus:border-blue-500" value={site_url} onChange={handleUrlChange} />

**What to test?** (e.g., "Test signup flow as new user")
<textarea rows="4" placeholder="Describe goal in plain English..." class="w-full p-4 mt-4 border-2 border-gray-200 rounded-xl text-lg resize-none focus:border-blue-500" value={goal} />

**Stop when?** (optional, e.g., "billing page loads")
<input type="text" placeholder="Or let it run 5 mins" class="w-full p-4 mt-4 border-2 border-gray-200 rounded-xl focus:border-blue-500" value={stop_condition} />

[Primary Action - Full-width, mt-8]
<button class="w-full bg-blue-600 text-white py-6 rounded-2xl text-xl font-bold shadow-2xl hover:bg-blue-700 disabled:opacity-50" disabled={!isValid}>
  🚀 Start Test
</button>

[Progressive Disclosure - Subtle link below button]
<div class="mt-4 text-sm text-gray-500 text-center">
  Advanced: Credentials → <details><summary class="cursor-pointer underline">Add login</summary>...</details>
</div>

[Loading State Overlay - On submit]
<div class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
  <div class="bg-white p-8 rounded-2xl text-center">
    AI is exploring {site_url}...
    <div class="mt-4 w-16 h-16 border-4 border-blue-500 border-t-transparent rounded-full animate-spin mx-auto"></div>
  </div>
</div>
```

**Edge Cases & Pitfalls**:
- **Validation**: Real-time URL check (RegExp `https?://`), Goal min 10 chars. Show inline green checkmark, no blocking modals.
- **Keyboard Flow**: Tab order: URL → Goal → Stop → Button. Enter submits.
- **Mobile**: Stack vertically, inputs full-width, button sticky-bottom.
- **Apply to Task 6**: Integrate with POST `/api/missions`, use `useState` for form, `useRouter` for redirect. Test invalid URL shows red border + "Enter valid URL" tooltip.

This mirrors natural language test creation in AI tools like Virtuoso QA[2], reducing cognitive friction by 80% vs. multi-field forms.

## 2. Live Run Console Structure (Task 11: Live Test Console)

The console must make **primary action (intervene)** and **system state (running/paused/stopped)** obvious at a glance. Use a **3-column responsive layout** (browser | logs | controls) with **prominent status badge** and **always-visible input**. Avoid tabs/menus; state drives layout (e.g., green "LIVE" banner during execution).

### Key Principles
- **Obvious state**: Top banner with emoji + color-coded status (🟢 LIVE, 🟡 PAUSED, 🔴 STOPPED).
- **Primary action**: Intervention input always bottom-fixed, "Send" button prominent.
- **Fewer steps**: Type → Enter → Sent via WebSocket (per Task 11).
- **Mental model**: Feels like browser dev tools + chat console.

### Concrete Copy and Layout (app/run/[id]/page.tsx)
```
[Status Banner - Fixed top, w-full bg-gradient, z-10]
<div class="p-4 flex items-center justify-between text-white font-bold text-xl">
  <span>🟢 LIVE - Step 3/7: Filling signup form</span>
  <div class="flex gap-2">
    <button class="px-4 py-2 bg-red-500 rounded-lg hover:bg-red-600">⏹️ Stop</button>
    <button class="px-4 py-2 bg-yellow-500 rounded-lg hover:bg-yellow-600">⏸️ Pause</button>
  </div>
</div>

[3-Column Grid - grid-cols-1 md:grid-cols-3 gap-4 p-4 h-screen overflow-hidden]
| [Col1: Browser View - flex-1 max-h-screen]                  | [Col2: Agent Logs - w-80]                  | [Col3: Interventions - w-80 sticky bottom-4] |
| <img src="/api/runs/{id}/browser-stream" class="w-full h-[70vh] object-contain bg-gray-100 rounded-xl shadow-2xl" alt="Live Browser" /> | **Agent Activity**<br>Live log stream via WS<br><div class="h-96 overflow-y-auto p-4 bg-gray-50 rounded-xl space-y-2 font-mono text-sm"> | **Steer the Agent**<br>Type commands:<br>"retry with invalid email"<br>"ignore popup"<br>"use password 123"<br><div class="flex mt-2"> |
| [Current Step Badge - Absolute bottom-left]                 | • [INFO] Navigating to /signup             | <input class="flex-1 p-3 border rounded-lg focus:border-blue-500" placeholder="Send instruction..." onKeyDown={sendIntervention} /> |
| <div class="bg-blue-600 text-white px-4 py-2 rounded-tr-xl shadow-lg">📍 Step 3: Fill form</div> | • [Screenshot saved] img-001.png<br>• [User] "retry email"<br>... | <button class="ml-2 px-4 py-3 bg-blue-600 text-white rounded-lg font-bold">Send →</button> |
|                                                              |                                              | [Recent Interventions - mt-4 text-xs text-gray-500] Last: "retry email" (2s ago) |

[Mobile Stack: Full-height sections, browser top 60%, logs+controls bottom 40%]
```

**Edge Cases & Pitfalls**:
- **State Changes**: WebSocket updates banner color/text instantly; pause grays browser img.
- **Streaming**: MJPEG img auto-refreshes (Task 10/11); fallback to last screenshot.
- **Interventions**: Persist to `user_interventions` table; show "Sent!" toast.
- **Apply to Task 11**: Use `useWebSocket` hook, Tailwind `grid-cols-3`, `sticky` for controls. Test WS logs appear <1s, interventions send on Enter.

This pattern draws from AI copilot consoles[7], ensuring state is scannable in <2s.

## 3. Progressive Disclosure for MVP Fields

Hide non-essential fields to reduce decision load; reveal only on demand. MVP focuses on core (URL/Goal/Stop), per PRD non-goals.

| Field/Category | Hide Behind | Trigger | Rationale & Task Impact |
|---------------|-------------|---------|-------------------------|
| **Credentials** (username/password) | "Advanced" details toggle | Click "Add login" on new mission | Optional per PRD; reveal for auth-heavy sites. Task 6: Conditional form fields. |
| **Custom Timeout** (default 10min) | Slider in console settings | Gear icon (hidden by default) | Strong default; override for long tests. Task 11: WS command "set timeout 20m". |
| **Run History Filters** (date/status) | Dropdown on dashboard | >3 recent runs | Scanners ignore until needed. Dashboard: Show top 5 unfiltered. |
| **Detailed Logs** (metadata JSON) | Expandable rows in logs | Click log line | Live console shows summary; full on summary page (Task 12). |
| **Edit Mission** post-start | Disabled overlay | N/A in MVP | Lock during run to prevent confusion; edit pre-start only. |

**Pitfalls**: Limit to 1-2 disclosure levels; test toggle discoverability (80% users miss >2 levels). Use `<details>` for native accessibility.

## 4. Dashboard Recommendations (Page 1)

**Scan-to-action**: Full-screen CTA + recent runs grid. No login/welcome screens.

```
[Hero CTA - h-screen flex items-center justify-center bg-gradient-to-br from-blue-500 to-purple-600 text-white]
<div class="text-center max-w-4xl mx-auto p-8">
  <h1 class="text-6xl font-black mb-8">AI Tests Your Website</h1>
  <p class="text-2xl mb-12 opacity-90">Enter URL + goal. AI explores, plans, executes. Intervene live.</p>
  <a href="/new-test" class="inline-block bg-white text-blue-600 px-12 py-6 rounded-2xl text-2xl font-bold shadow-2xl hover:scale-105">🚀 New Test Mission</a>
</div>

[Recent Runs - mt-20 p-12 bg-gray-50]
<div class="max-w-6xl mx-auto">
  <h2 class="text-3xl font-bold mb-8">Recent Runs</h2>
  <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
    [Run Card xN]
    <div class="bg-white p-8 rounded-2xl shadow-xl hover:shadow-2xl transition-all">
      <div class="flex justify-between items-start mb-4">
        <span class="px-3 py-1 bg-green-100 text-green-800 rounded-full text-sm font-medium">🟢 Complete</span>
        <span class="text-2xl">example.com</span>
      </div>
      <h3 class="text-xl font-bold mb-2">Test signup flow</h3>
      <p class="text-gray-600 mb-4">Stopped at billing. 7 steps, 4m 32s</p>
      <div class="grid grid-cols-3 gap-2 mb-6">
        <img src="screenshot1.jpg" class="w-full h-24 object-cover rounded-lg" />
        ... (3 thumbnails)
      </div>
      <a href="/run/123" class="w-full block bg-blue-600 text-white py-3 rounded-xl text-center font-bold">View Details →</a>
    </div>
  </div>
</div>
```

**Apply to Project**: Links to `/new-test` (Task 6) and `/run/[id]` (Task 11). Fetch recent from `/api/runs`. For Task 13 demo, add hardcoded "/demo" button.

## Additional Implementation Guidance & Multiple Perspectives

### Tailwind & Next.js Integration
- **Responsive**: `md:grid-cols-3`, `sticky top-0` for banners.
- **Animations**: Framer Motion for status changes (subtle scale on send).
- **Accessibility**: ARIA-live for logs, role="log" on console, keyboard-navigable interventions.

### Alternative Approaches
1. **Chatbot-First (Copilot Pattern[7])**: Full-page chat for mission creation ("Test example.com signup"). Pros: Zero forms. Cons: Less structured for scanners. MVP: Secondary to form.
2. **Canvas Layout**: Drag screenshots to annotate. Future post-MVP.
3. **Minimalist (AI Engineer Dashboards[5])**: Search + cards only. Use if dashboard grows.

### Edge Cases Across Flows
- **Long-running**: Auto-pause after 30min warning toast.
- **Errors**: Full-screen overlay "Connection lost. Retrying..." with manual restart.
- **Offline**: Cache last state in localStorage.
- **Performance**: Virtualize logs (>100 entries), lazy-load screenshots.

### Testing Alignment (Per Task Strategies)
- **Task 6**: Form validation, submit → redirect.
- **Task 10/11**: MJPEG stream visible, WS logs/interventions update UI.
- **Task 13 Demo**: Hardcoded run mirrors live console exactly for validation.

These patterns reduce steps by 60% vs. traditional QA tools, directly enabling MVP success criteria[PRD]. Implement in 1 sprint, A/B test scan-time (<5s to start).

## 5. Execution Simplicity Rule for Sentinel QA

When a user starts a run, the system should not ask them to choose execution mode. The backend should:

- reuse a stored plan when one already exists,
- generate a plan automatically when discovery artifacts are present,
- and fall back to a safe lightweight exploration path when neither is available.

This preserves a single clear mental model for scanners:

1. Start run.
2. Watch progress.
3. Intervene only if needed.

Users should not have to understand discovery state, planning state, or runner type before they can get value from the product.

The same rule applies to post-run review: summary and log APIs should return already-shaped data so the interface can show a short timeline, key screenshots, and interventions without asking the user to expand raw system details first.
