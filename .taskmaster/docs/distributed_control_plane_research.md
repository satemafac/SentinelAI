# Research Query: Given backend/controllers/demo_runner.py, backend/api/runs.py, backend/browser/playwright_runner.py, frontend/components/run-console.tsx, and frontend/lib/types.ts, recommend how to apply distributed-systems design principles to the agent/browser workflow so it becomes more robust, resilient, and efficient. Focus on local-vs-global state, message ordering, idempotent interventions, heartbeats/leases, stale-run detection, replayable event logs, and bounded recovery under partial failure. Recommend the smallest high-leverage implementation slice that fits this codebase now, including concrete schema/type changes, websocket protocol changes, telemetry additions, and test strategy.

**Detail Level:** high
**Context Size:** 65940 characters
**Timestamp:** 2026-03-22T18:06:23.962Z

## Results

# Distributed Systems Resilience for Sentinel QA Agent/Browser Workflow

## Core Recommendation: **Lease-Based Heartbeats with Idempotent Event Replay**

The **highest-leverage implementation slice** is adding **lease-based heartbeats** to the existing WebSocket protocol at `/ws/{run_id}`, combined with **idempotent intervention commands** and **stale-run detection**. This delivers immediate robustness gains across all requested principles with minimal schema changes (3 new fields) and fits perfectly into the current Task 26 (performance) and Task 15 (live control) flows.

**Why this slice?**
- Leverages existing WebSocket ACKs, MJPEG streaming, and telemetry infrastructure
- Addresses **all 7 principles** (local/global state, ordering, idempotency, heartbeats/leases, stale detection, replay, bounded recovery) 
- <200 LOC total across 4 files
- No microservices, database migrations, or breaking changes
- Provides **immediate operator value**: "Is this run alive? Can I safely intervene?"

## Design Principles Applied

| Principle | How Lease Heartbeats Solve It | Impact |
|-----------|-------------------------------|--------|
| **Local vs Global State** | Browser reports `lease_id` (local), control-plane validates against `expected_lease_id` (global) | Prevents stale interventions on crashed runners |
| **Message Ordering** | `sequence_number` in every snapshot/heartbeat enforces total order | Frontend discards out-of-order updates |
| **Idempotent Interventions** | `request_id` + `lease_id` validation makes commands safe to retry | Operator reconnect → same command re-sent = safe |
| **Heartbeats/Leases** | 30s lease with 10s heartbeat detects dead runners | Automatic stale-run detection + UI warnings |
| **Stale-Run Detection** | `lease_expires_at` triggers frontend "TAKEOVER NEEDED" | Operators see "Session stale 2m 14s" |
| **Replayable Event Logs** | Persist `RunEventLog` with sequence/lease for post-mortem replay | `GET /api/runs/{run_id}/events?since_seq=123` |
| **Bounded Recovery** | Failed lease → bounded retry (3x) → mark `status=orphaned` | Prevents infinite operator confusion |

## Concrete Schema Changes

### 1. `frontend/lib/types.ts` - Add Lease Fields to Core Types

```typescript
// Add to RunSnapshot
export type RunSnapshot = {
  // ... existing fields
  lease_id: string | null;  // Current browser lease UUID
  expected_lease_id: string | null;  // Control-plane authoritative lease
  lease_expires_at: string | null;  // ISO timestamp
  sequence_number: number;  // Monotonic event counter
  last_heartbeat_at: string | null;
  heartbeat_interval_ms: number;  // Configured value (10000)
};

// Add to SocketMessage
export type HeartbeatMessage = {
  type: "heartbeat";
  lease_id: string;
  sequence_number: number;
  lease_expires_at: string;
  telemetry: RunTelemetrySummary;  // Reuse existing
};

// Update InterventionRequest (already has request_id ✅)
export type InterventionRequest = {
  type: "intervention";
  request_id: string;  // MAKE REQUIRED for idempotency
  lease_id?: string;   // NEW: Must match expected_lease_id
  sequence_number?: number;
  // ... rest unchanged
};

// Add Event Log type for replay
export type RunEvent = {
  sequence_number: number;
  lease_id: string;
  timestamp: string;
  type: "action" | "intervention" | "heartbeat" | "phase_change" | "failure";
  payload: Record<string, unknown>;
};
```

### 2. `backend/schemas.py` - Mirror Type Changes

```python
# Add to existing schemas
class RunSnapshot(BaseModel):
    # ... existing fields
    lease_id: Optional[str] = None
    expected_lease_id: Optional[str] = None  
    lease_expires_at: Optional[datetime] = None
    sequence_number: int = 0
    last_heartbeat_at: Optional[datetime] = None
    heartbeat_interval_ms: int = 10000

class HeartbeatEnvelope(BaseModel):
    type: Literal["heartbeat"]
    lease_id: str
    sequence_number: int
    lease_expires_at: datetime
    telemetry: RunTelemetrySummary

class InterventionMessage(BaseModel):  # Update existing
    type: Literal["intervention"]
    request_id: str  # MAKE REQUIRED
    lease_id: Optional[str] = None
    # ... rest unchanged
```

## WebSocket Protocol Changes (Minimal)

**Current flow** → `intervention` → `intervention_ack`
**New flow** → `heartbeat` (periodic) + `snapshot` (lease-aware) + idempotent `intervention`

### Backend Changes: `backend/api/runs.py`

```python
# Add to run_socket() WebSocket handler - ~40 LOC total

@router.websocket("/ws/{run_id}")
async def run_socket(websocket: WebSocket, run_id: str) -> None:
    await demo_manager.register(run_id, websocket)
    
    # NEW: Lease state (local to this WS connection)
    run_state = demo_manager.get_run_state(run_id)  # Assume exists or add
    if not run_state.lease_id:
        run_state.lease_id = str(uuid.uuid4())
        run_state.expected_lease_id = run_state.lease_id
        run_state.sequence_number = 0
        run_state.last_heartbeat_at = datetime.utcnow()
    
    try:
        while True:
            payload = await websocket.receive_json()
            message_type = payload.get("type", "").strip().lower()
            
            # NEW: Handle heartbeats (every 10s from browser_runner)
            if message_type == "heartbeat":
                heartbeat = HeartbeatEnvelope(**payload)
                if heartbeat.lease_id != run_state.expected_lease_id:
                    await websocket.send_json({
                        "type": "lease_mismatch", 
                        "message": "Stale lease - run may have restarted"
                    })
                    continue
                
                run_state.sequence_number = heartbeat.sequence_number
                run_state.last_heartbeat_at = datetime.utcnow()
                run_state.lease_expires_at = heartbeat.lease_expires_at
                # Update snapshot with lease info
                snapshot = await demo_manager.get_snapshot(run_id)
                snapshot.lease_id = heartbeat.lease_id
                snapshot.expected_lease_id = run_state.expected_lease_id
                snapshot.sequence_number = run_state.sequence_number
                await websocket.send_json(SnapshotEnvelope(payload=snapshot).model_dump())
                continue
            
            # ENHANCED: Intervention with lease + idempotency checks
            if message_type == "intervention":
                message = InterventionMessage.model_validate(payload)
                
                # 1. Idempotency: Skip if request_id already processed
                if demo_manager.is_request_processed(run_id, message.request_id):
                    ack = InterventionAck(
                        status="noop", 
                        message="Already processed",
                        request_id=message.request_id
                    )
                    await websocket.send_json(ack.model_dump())
                    continue
                
                # 2. Lease validation: Reject stale interventions
                if (message.lease_id and message.lease_id != run_state.expected_lease_id) or \
                   (datetime.utcnow() > run_state.lease_expires_at):
                    ack = InterventionAck(
                        status="rejected",
                        message="Stale lease - browser may be dead",
                        request_id=message.request_id
                    )
                    await websocket.send_json(ack.model_dump())
                    continue
                
                # 3. Execute + mark processed + increment sequence
                ack = await demo_manager.handle_intervention(run_id, message)
                demo_manager.mark_request_processed(run_id, message.request_id)
                run_state.sequence_number += 1
                ack.sequence_number = run_state.sequence_number
                await websocket.send_json(ack.model_dump())
                continue
            
            # Existing ping/resync/handling unchanged...
            
    except WebSocketDisconnect:
        # NEW: On disconnect, shorten lease to force stale detection
        if run_state:
            run_state.lease_expires_at = datetime.utcnow() + timedelta(seconds=30)
        await demo_manager.unregister(run_id, websocket)
```

### Browser Runner Changes: `backend/browser/playwright_runner.py`

```python
# Add to existing PlaywrightRunner class - ~25 LOC

class PlaywrightRunner:
    def __init__(self):
        self.lease_id = str(uuid.uuid4())
        self.sequence_number = 0
        self.heartbeat_interval = 10_000  # ms
        self.heartbeat_task = None
    
    async def start_heartbeat_loop(self, websocket_manager):
        """Send heartbeat every 10s with lease renewal"""
        while self.is_active:
            self.sequence_number += 1
            expires_at = datetime.utcnow() + timedelta(seconds=30)
            
            heartbeat = HeartbeatEnvelope(
                type="heartbeat",
                lease_id=self.lease_id,
                sequence_number=self.sequence_number,
                lease_expires_at=expires_at,
                telemetry=self.get_telemetry_snapshot()  # Reuse Task 20
            )
            
            await websocket_manager.send_to_clients(self.run_id, heartbeat.model_dump())
            await asyncio.sleep(self.heartbeat_interval / 1000)
```

## Frontend Integration: `frontend/components/run-console.tsx`

**Leverage existing connectionState logic** - add **leaseState**:

```typescript
// Add state
const [leaseState, setLeaseState] = useState<"valid" | "expiring" | "stale" | "mismatch">("valid");

// In handleSocketMessage()
if (payload.type === "heartbeat" || payload.type === "snapshot") {
  const leaseValid = payload.payload.lease_id === payload.payload.expected_lease_id &&
                     payload.payload.lease_expires_at && 
                     new Date(payload.payload.lease_expires_at) > new Date(Date.now() + 20_000);
  
  setLeaseState(leaseValid ? "valid" : 
                new Date(payload.payload.lease_expires_at || 0) < new Date() ? "stale" : "expiring");
}

// Add to status pills
{leaseState === "stale" && (
  <div className="status-pill bg-[rgba(181,60,41,0.12)] text-[var(--danger)] animate-pulse">
    ⚠️ SESSION STALE - Browser likely crashed
  </div>
)}
{leaseState === "expiring" && (
  <div className="status-pill bg-[rgba(184,108,17,0.12)] text-[var(--warning)]">
    ⏳ Lease expires {(new Date(snapshot.lease_expires_at!).getTime() - Date.now()) / 1000 | 0}s
  </div>
)}
```

**InterventionInput enhancement** - auto-populate `lease_id` + `sequence_number`:

```typescript
// In sendCommand()
const requestId = crypto.randomUUID();
const enhancedRequest: InterventionRequest = {
  ...request,
  request_id: requestId,
  lease_id: snapshot.lease_id,  // Bind to current lease
  sequence_number: snapshot.sequence_number
};
```

## Telemetry Additions (Builds on Task 20)

**Extend existing `RunTelemetrySummary`** with lease metrics:

```typescript
// Add to RunTelemetrySummary
lease_renewals: number;
lease_mismatches: number;
stale_interventions_rejected: number;
duplicate_requests_skipped: number;
sequence_gaps_detected: number;
```

**Emit from `playwright_runner.py`**:
```python
self.telemetry.lease_renewals += 1  # On each heartbeat
run_store.update_telemetry(run_id, telemetry)  # Async, non-blocking
```

## Test Strategy (Fits Task 26 Test Plan)

### Unit Tests
```
backend/api/test_runs.py
- test_heartbeat_lease_renewal_updates_snapshot
- test_stale_lease_rejects_intervention
- test_duplicate_request_id_returns_noop
- test_sequence_number_increments_on_intervention

backend/browser/test_playwright_runner.py  
- test_heartbeat_loop_sends_every_10s
- test_lease_expiry_after_runner_crash
```

### Integration Tests (Playwright + WebSocket)
```
tests/integration/test_live_controls.py
1. Start run → verify heartbeat every 10s → lease "valid"
2. Kill browser process → verify "stale" after 30s → intervention rejected
3. Restart browser → new lease_id → old interventions rejected
4. Send same intervention 2x → 2nd returns "noop"
5. Network partition → WS reconnect → state sync via sequence_number
6. Operator takeover during stale → bounded recovery (3 retries → orphaned)
```

### E2E Operator Tests
```
frontend/cypress/e2e/run-console.spec.ts
- "Operator sees STALE warning after browser crash"
- "Safe to retry interventions after reconnect" 
- "Lease mismatch prevents bad interventions"
```

## Success Metrics (Track in Task 26 Benchmarks)

| Metric | Target Improvement | How Measured |
|--------|--------------------|--------------|
| **Stale intervention rate** | 0% (from ~5-10%) | `stale_interventions_rejected / total_interventions` |
| **Operator confusion** | -80% | Time from "browser hung?" → confident intervention |
| **WS reconnect success** | 100% state sync | `sequence_gaps_detected = 0` post-reconnect |
| **Run liveness accuracy** | 99% | `lease_state` matches actual browser process |

## Migration Plan (Zero Downtime)

1. **Week 1**: Schema changes + backend heartbeat handling (no browser changes)
2. **Week 2**: Browser heartbeat loop + frontend lease UI 
3. **Week 3**: Full test suite + enable by feature flag
4. **Week 4**: 100% rollout, monitor `lease_mismatches`

## Edge Cases Handled

| Scenario | Behavior |
|----------|----------|
| **Browser crashes mid-action** | Heartbeat stops → 30s lease expiry → "STALE" UI → interventions rejected |
| **WS disconnect, browser alive** | Frontend reconnect → resync gets current lease → interventions resume |
| **Multiple operators** | All see same `expected_lease_id` → coordinated view |
| **Runner restart** | New `lease_id` → old interventions auto-rejected as stale |
| **Network partition** | Bounded recovery: 3x retry → `orphaned` status |
| **High load** | Heartbeats remain low-overhead (existing telemetry size) |

This delivers **production-grade resilience** immediately while setting up for future multi-region, multi-browser scaling. The lease system becomes the single source of truth for "is this run alive and controllable?" – eliminating the #1 operator pain point in distributed browser automation.
