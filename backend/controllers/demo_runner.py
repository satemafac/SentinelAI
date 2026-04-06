from __future__ import annotations

import asyncio
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import Any
from urllib.parse import urljoin, urlparse
from uuid import uuid4

from fastapi import WebSocket
from playwright.async_api import Browser, BrowserContext, Page, Playwright

from backend.agents.browser_agent import AgentDecision, BrowserAgent, BrowserAgentConfig
from backend.agents.planner import ExecutionPlanner, PlannerOverrides
from backend.browser.recovery_engine import StructuredRecoveryEngine, StructuredRecoveryOutcome
from backend.browser.playwright_runner import (
    BrowserPlanStep,
    BrowserRunCallbacks,
    OperatorInterventionRequired,
    PlaywrightPlanRunner,
)
from backend.config import get_settings
from backend.controllers.run_budget import RunBudgetExceeded, RunBudgetTracker, allocate_phase_budgets
from backend.db import SessionLocal
from backend.persistence import RunStore
from backend.schemas import (
    InterventionAck,
    NormalizedIntervention,
    RecoveryState,
    RunFailureCategory,
    RunLogEntry,
    RunInterventionSummary,
    RunSnapshot,
    RunTelemetrySummary,
    SessionState,
    SnapshotEnvelope,
    StopConditionStatus,
    StreamStatus,
    derive_intervention_status,
    format_timestamp,
)


@dataclass
class DemoRunState:
    mission_id: str
    run_id: str
    site_url: str
    goal: str
    stop_condition: str
    credentials_hint: str | None = None
    planner_provider: str | None = None
    planner_model: str | None = None
    planner_api_key: str | None = None
    execution_mode: str = "plan"
    max_agent_steps: int = 8
    status: str = "queued"
    session_state: SessionState = "live"
    goal_phase: int = 1
    current_step: int = 0
    total_steps: int = 4
    current_step_label: str = "Waiting for the runner"
    logs: list[RunLogEntry] = field(default_factory=list)
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_intervention: str | None = None
    recent_interventions: list[RunInterventionSummary] = field(default_factory=list)
    latest_frame: bytes | None = None
    latest_frame_at: datetime | None = None
    last_frame_capture_issue: str | None = None
    last_persisted_frame_step_index: int = -1
    last_persisted_frame_label: str | None = None
    session_expires_at: datetime | None = None
    lease_id: str | None = None
    lease_expires_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    heartbeat_interval_ms: int = 10_000
    sequence_number: int = 0
    recovery_state: RecoveryState = "idle"
    recovery_attempts: int = 0
    last_agent_error: str | None = None
    operator_handoff_reason: str | None = None
    operator_handoff_source: str | None = None
    operator_handoff_at: datetime | None = None
    operator_note: str | None = None
    telemetry: RunTelemetrySummary = field(default_factory=RunTelemetrySummary)
    phase_started_at: dict[str, datetime] = field(default_factory=dict)
    step_index_offset: int = 0
    pause_gate: asyncio.Event = field(default_factory=asyncio.Event)
    page_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task[None] | None = None
    session_timeout_task: asyncio.Task[None] | None = None
    runner: PlaywrightPlanRunner | None = None
    budget_tracker: RunBudgetTracker | None = None
    playwright: Playwright | None = None
    browser: Browser | None = None
    context: BrowserContext | None = None
    page: Page | None = None
    processed_request_acks: dict[str, InterventionAck] = field(default_factory=dict)
    processed_request_order: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.pause_gate.set()

    def snapshot(self, *, screenshot_interval_seconds: float) -> RunSnapshot:
        stream_status, stream_available, stream_age_seconds = self._stream_health(
            screenshot_interval_seconds=screenshot_interval_seconds
        )
        telemetry = self.telemetry.model_copy(deep=True)
        if self.budget_tracker is not None:
            _apply_budget_snapshot_to_telemetry(telemetry, self.budget_tracker.snapshot())
        return RunSnapshot(
            mission_id=self.mission_id,
            run_id=self.run_id,
            site_url=self.site_url,
            goal=self.goal,
            stop_condition=self.stop_condition,
            credentials_hint=self.credentials_hint,
            planner_provider=self.planner_provider,
            planner_model=self.planner_model,
            execution_mode=self.execution_mode,  # type: ignore[arg-type]
            max_agent_steps=self.max_agent_steps if self.execution_mode == "browser_agent" else None,
            status=self.status,
            session_state=self.session_state,
            goal_phase=self.goal_phase,
            current_step=self.current_step,
            total_steps=self.total_steps,
            current_step_label=self.current_step_label,
            lease_id=self.lease_id,
            lease_expires_at=self.lease_expires_at.isoformat() if self.lease_expires_at is not None else None,
            last_heartbeat_at=self.last_heartbeat_at.isoformat() if self.last_heartbeat_at is not None else None,
            heartbeat_interval_ms=self.heartbeat_interval_ms,
            sequence_number=self.sequence_number,
            logs=self.logs[-40:],
            updated_at=format_timestamp(self.updated_at),
            last_intervention=self.last_intervention,
            recent_interventions=self.recent_interventions[-8:],
            stream_status=stream_status,
            stream_available=stream_available,
            stream_issue=self.last_frame_capture_issue,
            stream_age_seconds=stream_age_seconds,
            latest_frame_at=format_timestamp(self.latest_frame_at) if self.latest_frame_at is not None else None,
            session_expires_at=format_timestamp(self.session_expires_at)
            if self.session_expires_at is not None
            else None,
            recovery_state=self.recovery_state,
            recovery_attempts=self.recovery_attempts,
            last_agent_error=self.last_agent_error,
            operator_handoff_reason=self.operator_handoff_reason,
            operator_handoff_source=self.operator_handoff_source,
            operator_handoff_at=format_timestamp(self.operator_handoff_at)
            if self.operator_handoff_at is not None
            else None,
            operator_note=self.operator_note,
            telemetry=telemetry,
        )

    def _stream_health(self, *, screenshot_interval_seconds: float) -> tuple[StreamStatus, bool, float | None]:
        if self.latest_frame is None:
            if self.last_frame_capture_issue:
                return "unavailable", False, None
            return "idle", False, None

        if self.latest_frame_at is None:
            return "live", True, None

        age_seconds = max(
            0.0,
            round((datetime.now(timezone.utc) - self.latest_frame_at).total_seconds(), 1),
        )
        stale_after_seconds = max(2.0, screenshot_interval_seconds * 4)
        if age_seconds > stale_after_seconds:
            return "stale", True, age_seconds
        return "live", True, age_seconds


def _apply_budget_snapshot_to_telemetry(telemetry: RunTelemetrySummary, snapshot: dict[str, object]) -> None:
    telemetry.total_budget_ms = _int_or_none(snapshot.get("total_budget_ms"))
    telemetry.remaining_budget_ms = _int_or_none(snapshot.get("remaining_budget_ms"))
    telemetry.recovery_reserve_ms = _int_or_none(snapshot.get("recovery_reserve_ms"))
    telemetry.remaining_recovery_reserve_ms = _int_or_none(snapshot.get("remaining_recovery_reserve_ms"))
    telemetry.phase_budgets_ms = _coerce_int_map(snapshot.get("phase_budgets_ms"))
    telemetry.phase_spent_ms = _coerce_int_map(snapshot.get("phase_spent_ms"))
    telemetry.phase_remaining_ms = _coerce_int_map(snapshot.get("phase_remaining_ms"))
    telemetry.active_phase_budget_remaining_ms = _int_or_none(snapshot.get("active_phase_budget_remaining_ms"))


def _coerce_int_map(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    items: dict[str, int] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if not name:
            continue
        amount = _int_or_none(value)
        if amount is None:
            continue
        items[name] = amount
    return items


def _int_or_none(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return max(0, raw)
    if isinstance(raw, float):
        return max(0, int(raw))
    if isinstance(raw, str) and raw.strip().isdigit():
        return max(0, int(raw.strip()))
    return None


class DemoRunManager:
    def __init__(self) -> None:
        self._settings = get_settings()
        self._store = RunStore(SessionLocal, self._settings.artifacts_path)
        self._planner = ExecutionPlanner(self._settings)
        self._browser_agent = BrowserAgent(self._settings)
        self._runs: dict[str, DemoRunState] = {}
        self._connections: dict[str, set[WebSocket]] = defaultdict(set)
        self._guard = asyncio.Lock()

    async def create_run(
        self,
        *,
        site_url: str,
        goal: str,
        stop_condition: str,
        credentials_hint: str | None,
        planner_provider: str | None = None,
        planner_model: str | None = None,
        planner_api_key: str | None = None,
        execution_mode: str | None = None,
        max_agent_steps: int | None = None,
        autostart: bool = True,
    ) -> DemoRunState:
        mission_id = uuid4().hex
        run_id = uuid4().hex[:10]
        resolved_provider = (planner_provider or self._settings.planner_provider).lower()
        resolved_model = planner_model or self._settings.planner_model
        resolved_mode = execution_mode or ("browser_agent" if resolved_provider != "heuristic" else "plan")
        run = DemoRunState(
          mission_id=mission_id,
          run_id=run_id,
          site_url=site_url,
          goal=goal,
          stop_condition=stop_condition,
          credentials_hint=credentials_hint,
          planner_provider=resolved_provider,
          planner_model=resolved_model,
          planner_api_key=planner_api_key,
          execution_mode=resolved_mode,
          max_agent_steps=max_agent_steps or 8,
          heartbeat_interval_ms=self._settings.control_heartbeat_interval_ms,
          total_steps=0 if resolved_mode == "browser_agent" else self._settings.demo_max_steps,
        )
        self._ensure_control_lease(run, rotate=True)
        await asyncio.to_thread(
            self._store.create_mission_run,
            mission_id=mission_id,
            run_id=run_id,
            site_url=site_url,
            goal=goal,
            stop_condition=stop_condition,
            total_steps=run.total_steps,
            planner_provider=resolved_provider,
            planner_model=resolved_model,
            max_agent_steps=run.max_agent_steps if resolved_mode == "browser_agent" else None,
        )
        await self._append_log(
            run,
            "info",
            "Mission accepted. Starting browser session."
            if autostart
            else (
                "Mission accepted. Preparing direct browser execution."
                if resolved_mode == "browser_agent"
                else "Mission accepted. Preparing discovery and planning."
            ),
        )

        await self._register_run(run)
        if autostart:
            self._launch_run_task(run)
        return run

    async def create_run_from_mission(
        self,
        *,
        mission_id: str,
        credentials_hint: str | None = None,
        planner_provider: str | None = None,
        planner_model: str | None = None,
        planner_api_key: str | None = None,
        execution_mode: str | None = None,
        max_agent_steps: int | None = None,
        autostart: bool = True,
    ) -> DemoRunState | None:
        mission = await asyncio.to_thread(self._store.get_mission_record, mission_id)
        if mission is None:
            return None

        run_id = uuid4().hex[:10]
        resolved_provider = (planner_provider or self._settings.planner_provider).lower()
        resolved_model = planner_model or self._settings.planner_model
        resolved_mode = execution_mode or ("browser_agent" if resolved_provider != "heuristic" else "plan")
        run = DemoRunState(
            mission_id=mission.id,
            run_id=run_id,
            site_url=mission.site_url,
            goal=mission.goal,
            stop_condition=mission.stop_condition,
            credentials_hint=credentials_hint,
            planner_provider=resolved_provider,
            planner_model=resolved_model,
            planner_api_key=planner_api_key,
            execution_mode=resolved_mode,
            max_agent_steps=max_agent_steps or 8,
            heartbeat_interval_ms=self._settings.control_heartbeat_interval_ms,
            total_steps=0 if resolved_mode == "browser_agent" else self._settings.demo_max_steps,
        )
        self._ensure_control_lease(run, rotate=True)
        created = await asyncio.to_thread(
            self._store.create_run_for_mission,
            mission_id=mission.id,
            run_id=run_id,
            total_steps=run.total_steps,
            planner_provider=resolved_provider,
            planner_model=resolved_model,
            max_agent_steps=run.max_agent_steps if resolved_mode == "browser_agent" else None,
        )
        if created is None:
            return None

        await self._append_log(
            run,
            "info",
            "Mission accepted. Starting browser session."
            if autostart
            else (
                "Mission accepted. Preparing direct browser execution."
                if resolved_mode == "browser_agent"
                else "Mission accepted. Preparing discovery and planning."
            ),
        )

        await self._register_run(run)
        if autostart:
            self._launch_run_task(run)
        return run

    def get_run(self, run_id: str) -> DemoRunState | None:
        return self._runs.get(run_id)

    async def get_snapshot(self, run_id: str) -> RunSnapshot | None:
        run = self.get_run(run_id)
        if run is not None:
            return run.snapshot(screenshot_interval_seconds=self._settings.screenshot_interval_seconds)

        return await asyncio.to_thread(self._store.get_snapshot, run_id)

    async def update_run_banner(
        self,
        run_id: str,
        *,
        status: str | None = None,
        current_step: int | None = None,
        total_steps: int | None = None,
        current_step_label: str | None = None,
        ended: bool = False,
    ) -> DemoRunState | None:
        run = self.get_run(run_id)
        if run is None:
            return None

        if status is not None:
            run.status = status
        if current_step is not None:
            run.current_step = current_step
        if total_steps is not None:
            run.total_steps = total_steps
        if current_step_label is not None:
            run.current_step_label = current_step_label
        if ended:
            run.session_state = "ended"
            run.session_expires_at = None
            self._clear_control_lease(run)

        self._touch_run(run)
        await self._persist_run_state(run, ended=ended)
        await self._broadcast_snapshot(run)
        return run

    async def emit_log(
        self,
        run_id: str,
        level: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        run = self.get_run(run_id)
        if run is None:
            return

        await self._append_log(run, level, message, metadata=metadata)
        await self._broadcast_snapshot(run)

    async def wait_for_resume(self, run_id: str) -> None:
        run = self.get_run(run_id)
        if run is None:
            return

        await self._wait_for_resume(run)

    async def execute_registered_run(self, run_id: str, *, reset_budget: bool = True) -> None:
        run = self.get_run(run_id)
        if run is None:
            return

        await self._execute_run(run, reset_budget=reset_budget)

    async def configure_run_budget(
        self,
        run: DemoRunState,
        *,
        phases: list[str],
        reset: bool = True,
    ) -> None:
        if not reset and run.budget_tracker is not None:
            self._sync_budget_telemetry(run)
            await self._persist_run_state(run)
            return

        total_budget_ms = max(5_000, int(self._settings.demo_max_runtime_seconds * 1000))
        recovery_reserve_ms = self._resolve_recovery_reserve_ms(run, total_budget_ms)
        phase_weights = self._phase_budget_weights(run, phases)
        run.budget_tracker = RunBudgetTracker(
            total_budget_ms=total_budget_ms,
            recovery_reserve_ms=recovery_reserve_ms,
            phase_budgets_ms=allocate_phase_budgets(
                total_budget_ms=total_budget_ms,
                recovery_reserve_ms=recovery_reserve_ms,
                phase_weights=phase_weights,
            ),
        )
        self._sync_budget_telemetry(run)
        await self._persist_run_state(run)

    def _resolve_recovery_reserve_ms(self, run: DemoRunState, total_budget_ms: int) -> int:
        # Browser-agent runs are exploratory and need more active execution time up front.
        # Keep a smaller reserve to avoid early budget exhaustion before first useful decisions.
        if run.execution_mode == "browser_agent":
            return min(
                max(3_000, int(total_budget_ms * 0.1)),
                max(3_000, total_budget_ms // 5),
            )
        return min(
            max(4_000, int(total_budget_ms * 0.2)),
            max(4_000, total_budget_ms // 3),
        )

    async def run_with_budget(
        self,
        run: DemoRunState,
        *,
        phase: str,
        operation,
    ):
        tracker = run.budget_tracker
        if tracker is None:
            return await operation()

        allowed_ms = tracker.begin_phase(phase)
        self._sync_budget_telemetry(run)
        await self._persist_run_state(run)
        try:
            return await asyncio.wait_for(operation(), timeout=max(0.001, allowed_ms / 1000))
        except asyncio.TimeoutError as exc:
            raise RunBudgetExceeded(
                f"The {phase} phase exhausted its budget before the mission could finish.",
                phase=phase,
            ) from exc
        finally:
            tracker.finish_phase(phase)
            self._sync_budget_telemetry(run)
            await self._persist_run_state(run)

    def _phase_budget_weights(self, run: DemoRunState, phases: list[str]) -> dict[str, int]:
        weights: dict[str, int] = {}
        for phase in phases:
            if phase == "discovery":
                weights[phase] = 2
            elif phase == "planning":
                weights[phase] = 2
            elif phase == "browser_execution":
                weights[phase] = 6 if run.execution_mode == "browser_agent" else 5
            elif phase == "recovery":
                weights[phase] = 0
            else:
                weights[phase] = 1
        return weights

    def _sync_budget_telemetry(self, run: DemoRunState) -> None:
        tracker = run.budget_tracker
        run.telemetry.control_sequence_number = run.sequence_number
        if tracker is None:
            return
        _apply_budget_snapshot_to_telemetry(run.telemetry, tracker.snapshot())

    async def fail_run(self, run_id: str, message: str) -> None:
        run = self.get_run(run_id)
        if run is None:
            return

        run.status = "failed"
        run.session_state = "ended"
        run.session_expires_at = None
        self._clear_control_lease(run)
        run.current_step_label = message
        await self._persist_run_state(run, ended=True)
        await self._append_log(
            run,
            "error",
            message,
            metadata={"event": "failure", "category": self._classify_failure(message)},
        )
        await self._broadcast_snapshot(run)

    async def register(self, run_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections[run_id].add(websocket)

        run = self.get_run(run_id)
        if run is not None:
            self._renew_control_lease(run)
            await websocket.send_json(
                SnapshotEnvelope(
                    payload=run.snapshot(screenshot_interval_seconds=self._settings.screenshot_interval_seconds)
                ).model_dump()
            )

    async def unregister(self, run_id: str, websocket: WebSocket) -> None:
        self._connections[run_id].discard(websocket)

    async def observe_socket_heartbeat(self, run_id: str) -> DemoRunState | None:
        run = self.get_run(run_id)
        if run is None:
            return None

        self._renew_control_lease(run)
        return run

    async def prepare_socket_intervention(
        self,
        run_id: str,
        *,
        request_id: str | None,
        lease_id: str | None,
    ) -> InterventionAck | None:
        run = self.get_run(run_id)
        if run is None:
            return InterventionAck(message="Run not found.", status="rejected", request_id=request_id)

        self._ensure_control_lease(run)
        cached_ack = self._lookup_processed_request_ack(run, request_id)
        if cached_ack is not None:
            run.telemetry.duplicate_request_count += 1
            await self._persist_run_state(run)
            return cached_ack.model_copy(update={"replayed": True})

        now = datetime.now(timezone.utc)
        if lease_id and run.lease_id and lease_id != run.lease_id:
            run.telemetry.stale_intervention_rejections += 1
            self._touch_run(run, now)
            await self._persist_run_state(run)
            return self._decorate_control_ack(
                run,
                InterventionAck(
                    message="Rejected: This command belongs to an older browser lease. Resync before retrying.",
                    status="rejected",
                    request_id=request_id,
                ),
            )
        if run.lease_expires_at is not None and now > run.lease_expires_at:
            run.telemetry.stale_intervention_rejections += 1
            self._touch_run(run, now)
            await self._persist_run_state(run)
            return self._decorate_control_ack(
                run,
                InterventionAck(
                    message="Rejected: The control lease expired. Resync before sending another command.",
                    status="rejected",
                    request_id=request_id,
                ),
            )

        return None

    def finalize_socket_intervention(
        self,
        run_id: str,
        *,
        request_id: str | None,
        ack: InterventionAck,
    ) -> InterventionAck:
        run = self.get_run(run_id)
        if run is None:
            return ack

        self._renew_control_lease(run)
        decorated = self._decorate_control_ack(
            run,
            ack.model_copy(update={"request_id": request_id or ack.request_id}),
        )
        self._cache_processed_request_ack(run, request_id=request_id, ack=decorated)
        return decorated

    async def _register_run(self, run: DemoRunState) -> None:
        async with self._guard:
            self._runs[run.run_id] = run

    def _launch_run_task(
        self,
        run: DemoRunState,
        *,
        start_from_current_page: bool = False,
        ignore_stored_plan: bool = False,
        reset_budget: bool = True,
    ) -> None:
        run.task = asyncio.create_task(
            self._execute_run(
                run,
                start_from_current_page=start_from_current_page,
                ignore_stored_plan=ignore_stored_plan,
                reset_budget=reset_budget,
            )
        )

    async def stream_frames(self, run_id: str):
        boundary = self._settings.stream_boundary.encode()
        last_emitted_at: datetime | None = None

        while True:
            run = self.get_run(run_id)
            if run is None:
                break

            if run.latest_frame is None or run.latest_frame_at is None:
                await asyncio.sleep(0.1)
                continue
            if run.latest_frame_at == last_emitted_at:
                await asyncio.sleep(0.05)
                continue

            yield (
                b"--" + boundary + b"\r\n"
                b"Content-Type: image/jpeg\r\n"
                b"Cache-Control: no-cache\r\n\r\n" + run.latest_frame + b"\r\n"
            )
            last_emitted_at = run.latest_frame_at

    async def handle_intervention(self, run_id: str, command: str) -> InterventionAck:
        run = self.get_run(run_id)
        if run is None:
            return InterventionAck(message="Run not found.", status="rejected")

        self._sync_active_page(run)

        raw_command = command.strip()
        if not raw_command:
            return InterventionAck(message="Empty command ignored.", status="noop")
        intervention = NormalizedIntervention.from_legacy_command(raw_command)
        normalized = intervention.to_legacy_command()
        lowered = normalized.lower()

        run.last_intervention = normalized
        self._touch_run(run)

        if intervention.action == "note":
            ack = await self._record_operator_note(run, note=intervention.note or "")
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if intervention.action == "operator_takeover":
            ack = await self._begin_operator_takeover(
                run,
                note=intervention.note,
                source="manual",
            )
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if intervention.action == "return_to_agent":
            ack = await self._return_to_agent(run, note=intervention.note)
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if lowered == "stop":
            ack = await self._stop_or_end_session(run)
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if run.session_state == "ended":
            ack = InterventionAck(
                message="The live session has already ended. Start another run to keep browsing.",
                status="rejected",
            )
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if lowered.startswith("continue goal"):
            if run.status != "completed" or run.session_state != "goal_completed":
                ack = InterventionAck(
                    message="Finish the current goal phase before continuing with a new goal.",
                    status="rejected",
                )
                await self._persist_intervention(run, normalized, ack.message)
                return ack
            if run.page is None:
                ack = InterventionAck(message="The page is not ready yet.", status="noop")
                await self._persist_intervention(run, normalized, ack.message)
                return ack

            goal_text, stop_condition = self._parse_continue_goal_command(normalized)
            ack = await self._continue_with_new_goal(
                run,
                goal=goal_text,
                stop_condition=stop_condition,
            )
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if lowered == "pause":
            run.pause_gate.clear()
            run.status = "paused"
            self._set_recovery_state(run, state="operator_active", attempts=0)
            await self._append_log(run, "warning", "Paused by operator.")
            await self._persist_run_state(run)
            await self._broadcast_snapshot(run)
            ack = InterventionAck(message="Run paused.", status="completed")
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if lowered == "resume":
            run.pause_gate.set()
            run.status = "running"
            self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
            await self._append_log(run, "success", "Resumed by operator.")
            await self._persist_run_state(run)
            await self._broadcast_snapshot(run)
            ack = InterventionAck(message="Run resumed.", status="completed")
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        if run.page is None:
            ack = InterventionAck(message="The page is not ready yet.", status="noop")
            await self._persist_intervention(run, normalized, ack.message)
            return ack

        queued_before_execution = run.page_lock.locked()
        if queued_before_execution:
            await self._append_log(
                run,
                "info",
                "Queued operator intervention until the current browser action finished.",
            )
        if run.execution_mode == "browser_agent":
            self._set_recovery_state(run, state="operator_active", attempts=0)
            await self._persist_run_state(run)
            await self._broadcast_snapshot(run)

        async with run.page_lock:
            self._sync_active_page(run)
            try:
                ack_status = "completed"
                ack_message = f"Sent: {normalized}"
                if lowered in {"scroll", "scroll down"}:
                    await run.page.mouse.wheel(0, 900)
                    await self._append_log(run, "info", "Applied intervention: scroll down.")
                elif lowered.startswith("scroll "):
                    amount = self._parse_scroll_amount(normalized)
                    await run.page.mouse.wheel(0, amount)
                    await self._append_log(run, "info", f"Applied intervention: scroll {amount}.")
                elif lowered.startswith("click selector"):
                    selector = self._parse_click_selector(normalized)
                    if run.runner is not None:
                        await run.runner._click_target(selector)
                    else:
                        await run.page.locator(selector).first.click()
                    await self._append_log(run, "info", f"Applied intervention: click {selector}.")
                elif lowered.startswith("click "):
                    try:
                        x_pos, y_pos = self._parse_click_coordinates(normalized)
                    except ValueError:
                        click_target = normalized[6:].strip()
                        if not click_target:
                            raise
                        if run.runner is None:
                            raise
                        await run.runner._click_target(click_target)
                        await self._append_log(run, "info", f"Applied intervention: click {click_target}.")
                    else:
                        await run.page.mouse.click(x_pos, y_pos)
                        await self._append_log(run, "info", f"Applied intervention: click {x_pos}, {y_pos}.")
                elif lowered in {"open first link", "first link"}:
                    await self._open_first_link(run)
                    await self._append_log(run, "info", "Applied intervention: open first link.")
                elif lowered in {"home", "go home"}:
                    await run.page.goto(run.site_url, wait_until="domcontentloaded")
                    await self._append_log(run, "info", "Applied intervention: return to homepage.")
                elif lowered.startswith("type "):
                    selector, text_value = self._parse_type_command(normalized)
                    await run.page.fill(selector, text_value)
                    await self._append_log(run, "info", f"Applied intervention: type into {selector}.")
                elif lowered.startswith("open "):
                    destination = normalized[5:].strip()
                    outcome = await self._open_destination(run, destination)
                    await self._append_log(run, "info", outcome)
                elif lowered.startswith("wait "):
                    duration_ms = self._parse_wait_command(normalized)
                    await run.page.wait_for_timeout(duration_ms)
                    await self._append_log(run, "info", f"Applied intervention: wait {duration_ms}ms.")
                elif lowered.startswith("recover "):
                    strategy = self._parse_recovery_command(normalized)
                    self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
                    await run.page.wait_for_timeout(600)
                    await self._append_log(
                        run,
                        "success",
                        f"Applied recovery command: {strategy}. The agent will re-plan from the current page state.",
                    )
                elif lowered in {"screenshot", "capture"}:
                    await self._append_log(run, "info", "Applied intervention: capture screenshot.")
                else:
                    ack_status = "noop"
                    ack_message = f"Ignored: {normalized}"
                    await self._append_log(run, "warning", f"Unrecognized command kept as note: {normalized}")

                if run.execution_mode == "browser_agent":
                    self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
                    await self._persist_run_state(run)
                if run.session_state == "goal_completed":
                    self._schedule_session_timeout(run)
                await self._capture_frame(run)
                await self._broadcast_snapshot(run)
                ack = InterventionAck(
                    message=ack_message,
                    status=ack_status,
                    queued=queued_before_execution,
                )
                await self._persist_intervention(run, normalized, ack.message)
                return ack
            except Exception as exc:  # noqa: BLE001
                if run.execution_mode == "browser_agent":
                    self._set_recovery_state(run, state="needs_operator", last_error=str(exc))
                    await self._persist_run_state(run)
                await self._append_log(
                    run,
                    "error",
                    f"Intervention failed: {exc}",
                    metadata={"event": "failure", "category": self._classify_failure(str(exc))},
                )
                await self._broadcast_snapshot(run)
                ack = InterventionAck(message=f"Failed: {normalized}", status="failed", queued=queued_before_execution)
                await self._persist_intervention(run, normalized, ack.message)
                return ack

    async def _execute_run(
        self,
        run: DemoRunState,
        *,
        start_from_current_page: bool = False,
        ignore_stored_plan: bool = False,
        reset_budget: bool = True,
    ) -> None:
        await self._cancel_session_timeout(run)
        if reset_budget or run.budget_tracker is None:
            await self.configure_run_budget(
                run,
                phases=(
                    ["browser_execution", "recovery"]
                    if run.execution_mode == "browser_agent"
                    else ["planning", "browser_execution", "recovery"]
                ),
                reset=True,
            )
        total_timeout_seconds = max(
            0.001,
            ((run.budget_tracker.remaining_total_ms() if run.budget_tracker is not None else 0) or 1) / 1000,
        )
        execution_started_at = perf_counter()
        try:
            await asyncio.wait_for(
                self._run_script(
                    run,
                    start_from_current_page=start_from_current_page,
                    ignore_stored_plan=ignore_stored_plan,
                ),
                timeout=total_timeout_seconds,
            )
        except RunBudgetExceeded as exc:
            run.status = "stopped"
            run.session_state = "ended"
            run.session_expires_at = None
            self._clear_control_lease(run)
            run.current_step_label = str(exc)
            await self._persist_run_state(run, ended=True)
            await self._append_log(
                run,
                "warning",
                str(exc),
                metadata={"event": "failure", "category": "budget_exhausted"},
            )
            await self._broadcast_snapshot(run)
        except asyncio.TimeoutError:
            run.status = "stopped"
            run.session_state = "ended"
            run.session_expires_at = None
            self._clear_control_lease(run)
            run.current_step_label = "Run stopped after the total budget was exhausted."
            await self._persist_run_state(run, ended=True)
            await self._append_log(
                run,
                "warning",
                "Run stopped after the total budget was exhausted.",
                metadata={"event": "failure", "category": "budget_exhausted"},
            )
            await self._broadcast_snapshot(run)
        except asyncio.CancelledError:
            if run.session_state != "ended":
                run.status = "stopped"
                run.session_state = "ended"
                run.session_expires_at = None
                self._clear_control_lease(run)
                run.current_step_label = "Run cancelled."
                await self._persist_run_state(run, ended=True)
                await self._append_log(run, "warning", "Run cancelled.")
                await self._broadcast_snapshot(run)
            raise
        except OperatorInterventionRequired as exc:
            await self._enter_operator_handoff(
                run,
                reason=exc.chokepoint.summary,
                source=f"challenge:{exc.chokepoint.kind}",
            )
        except Exception as exc:  # noqa: BLE001
            run.status = "failed"
            run.session_state = "ended"
            run.session_expires_at = None
            self._clear_control_lease(run)
            if not run.current_step_label.lower().startswith("step"):
                run.current_step_label = str(exc) or "The run hit an error."
            await self._persist_run_state(run, ended=True)
            await self._append_log(
                run,
                "error",
                f"Run failed: {exc}",
                metadata={"event": "failure", "category": self._classify_failure(str(exc))},
            )
            await self._broadcast_snapshot(run)
        finally:
            await self._append_log(
                run,
                "info",
                "Browser execution finished.",
                metadata={
                    "event": "phase",
                    "phase": "browser_execution",
                    "status": "completed",
                    "duration_ms": max(0, int((perf_counter() - execution_started_at) * 1000)),
                },
            )
            if run.session_state == "ended":
                await self._shutdown_browser(run)
            if run.task is asyncio.current_task():
                run.task = None

    async def _run_script(
        self,
        run: DemoRunState,
        *,
        start_from_current_page: bool = False,
        ignore_stored_plan: bool = False,
    ) -> None:
        plan = await self._resolve_execution_plan(run, goal=run.goal, ignore_stored_plan=ignore_stored_plan)
        unsupported_reason = self._unsupported_goal_reason(run, plan)
        if unsupported_reason is not None:
            run.status = "failed"
            run.session_state = "ended"
            run.session_expires_at = None
            self._clear_control_lease(run)
            run.current_step = 0
            run.total_steps = len(plan)
            run.current_step_label = unsupported_reason
            await self._persist_run_state(run, ended=True)
            await self._append_log(
                run,
                "error",
                unsupported_reason,
                metadata={"event": "failure", "category": self._classify_failure(unsupported_reason)},
            )
            await self._broadcast_snapshot(run)
            return

        if start_from_current_page and plan:
            plan = self._adapt_plan_for_current_page(run, plan)

        run.total_steps = 0 if run.execution_mode == "browser_agent" else len(plan)
        run.current_step = 0
        run.session_state = "live"
        run.session_expires_at = None
        run.current_step_label = "Preparing the browser runner."
        self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
        await self._persist_run_state(run)
        if run.execution_mode != "browser_agent":
            await self._seed_plan_steps(run, plan)
        await self._broadcast_snapshot(run)

        if run.runner is None or run.page is None or run.page.is_closed():
            await self._start_browser_session(run, capture_initial_frame=True)
        elif start_from_current_page:
            await self._append_log(
                run,
                "info",
                f"Reusing the live browser session for goal phase {run.goal_phase}.",
            )
            async with run.page_lock:
                await self._capture_frame(run)

        if start_from_current_page:
            async with run.page_lock:
                evaluation = await self._check_completion_from_current_page(run)
            if evaluation is not None and evaluation.matched:
                await self._append_log(
                    run,
                    "success",
                    "Current page already satisfies the stop condition. Skipping execution.",
                    metadata={
                        "event": "stop_condition",
                        "status": evaluation.status,
                        "reason": evaluation.reason,
                    },
                )
                await self._mark_goal_completed(
                    run,
                    completed_steps=0,
                    log_message=(
                        f"Goal phase {run.goal_phase} was already complete on the current page. "
                        "The live session is still available for follow-up commands or a new goal."
                    ),
                )
                return

        if run.telemetry.active_phase != "browser_execution":
            await self._append_log(
                run,
                "info",
                "Starting browser execution.",
                metadata={"event": "phase", "phase": "browser_execution", "status": "started"},
            )

        callbacks = BrowserRunCallbacks(
            on_step_started=lambda index, step: self._on_step_started(run, index, step),
            on_step_completed=lambda index, step: self._on_step_completed(run, index, step),
            on_step_failed=lambda index, step, exc: self._on_step_failed(run, index, step, exc),
            on_recovery=lambda decision, exc: self._attempt_structured_recovery(run, decision, exc),
            on_log=lambda level, message, metadata=None: self._emit_runner_log(run, level, message, metadata),
            on_capture_frame=lambda: self._capture_frame(run),
            on_wait_for_resume=lambda: self._wait_for_resume(run),
            on_observe_window=self._observe_window,
        )
        if run.execution_mode == "browser_agent":
            agent_config = self._build_agent_config(run)
            await self._append_log(
                run,
                "info",
                f"Running general browser agent with {agent_config.provider}/{agent_config.model} for up to {agent_config.max_steps} decisions.",
            )
            completed_steps = await self._run_browser_agent_with_restart(
                run,
                callbacks=callbacks,
                agent_config=agent_config,
                start_from_current_page=start_from_current_page,
            )
            run.current_step = completed_steps
            if completed_steps > 0:
                run.total_steps = completed_steps
        else:
            completed_steps = await self.run_with_budget(
                run,
                phase="browser_execution",
                operation=lambda: run.runner.run(
                    plan=plan,
                    goal=run.goal,
                    stop_condition=run.stop_condition,
                    page_lock=run.page_lock,
                    callbacks=callbacks,
                ),
            )
            run.current_step = completed_steps
            if completed_steps > 0:
                run.total_steps = completed_steps

        if run.status == "running":
            await self._mark_goal_completed(run, completed_steps=run.current_step)

    async def _start_browser_session(
        self,
        run: DemoRunState,
        *,
        capture_initial_frame: bool,
        safe_launch: bool = False,
    ) -> None:
        run.runner = PlaywrightPlanRunner(
            site_url=run.site_url,
            screenshot_interval_seconds=self._settings.screenshot_interval_seconds,
            profile_mode=self._settings.browser_profile_mode,
            cdp_url=self._settings.browser_cdp_url,
            safe_launch=safe_launch,
        )
        try:
            await run.runner.start()
            run.playwright = run.runner.playwright
            run.browser = run.runner.browser
            run.context = run.runner.context
            run.page = run.runner.page
            run.last_frame_capture_issue = None
            self._ensure_control_lease(run, rotate=True)
            profile = getattr(run.runner, "profile", None)
            if getattr(profile, "mode", "managed") == "attached":
                message = "Browser session attached over CDP."
            elif safe_launch:
                message = "Browser session ready in safe-launch mode."
            else:
                channel = run.runner.browser_channel
                message = f"Browser session ready ({channel} channel)." if channel else "Browser session ready."
            await self._append_log(run, "success", message)
            if capture_initial_frame:
                async with run.page_lock:
                    await self._capture_frame(run)
        except Exception as exc:  # noqa: BLE001
            if safe_launch or not self._should_retry_browser_startup(run, exc):
                raise

            await self._append_log(
                run,
                "warning",
                "Browser bootstrap became unstable before the first decision. Retrying once with a safer browser launch profile.",
            )
            await self._shutdown_browser(run)
            run.latest_frame = None
            run.latest_frame_at = None
            run.last_frame_capture_issue = None
            await self._start_browser_session(
                run,
                capture_initial_frame=capture_initial_frame,
                safe_launch=True,
            )

    async def _execute_browser_agent_once(
        self,
        run: DemoRunState,
        *,
        callbacks: BrowserRunCallbacks,
        agent_config: BrowserAgentConfig,
        start_from_current_page: bool,
    ) -> int:
        return await self.run_with_budget(
            run,
            phase="browser_execution",
            operation=lambda: run.runner.run_agent(
                goal=run.goal,
                stop_condition=run.stop_condition,
                credentials_hint=run.credentials_hint,
                agent=self._browser_agent,
                agent_config=agent_config,
                page_lock=run.page_lock,
                callbacks=callbacks,
                start_from_current_page=start_from_current_page,
            ),
        )

    async def _run_browser_agent_with_restart(
        self,
        run: DemoRunState,
        *,
        callbacks: BrowserRunCallbacks,
        agent_config: BrowserAgentConfig,
        start_from_current_page: bool,
    ) -> int:
        try:
            return await self._execute_browser_agent_once(
                run,
                callbacks=callbacks,
                agent_config=agent_config,
                start_from_current_page=start_from_current_page,
            )
        except OperatorInterventionRequired as exc:
            await self._enter_operator_handoff(
                run,
                reason=exc.chokepoint.summary,
                source=f"challenge:{exc.chokepoint.kind}",
            )
            return run.current_step
        except Exception as exc:  # noqa: BLE001
            if not self._should_restart_browser_agent_session(run, exc):
                raise

            await self._append_log(
                run,
                "warning",
                "The initial browser session became unstable before the first decision. Restarting once with a safer browser launch profile.",
            )
            await self._shutdown_browser(run)
            run.latest_frame = None
            run.latest_frame_at = None
            run.last_frame_capture_issue = None
            await self._start_browser_session(run, capture_initial_frame=True, safe_launch=True)
            return await self._execute_browser_agent_once(
                run,
                callbacks=callbacks,
                agent_config=agent_config,
                start_from_current_page=False,
            )

    def _should_restart_browser_agent_session(self, run: DemoRunState, exc: Exception) -> bool:
        if run.execution_mode != "browser_agent":
            return False
        if run.current_step > 0:
            return False
        message = str(exc).lower()
        return (
            "browser page crashed while waiting for the page to finish loading" in message
            or "browser page crashed while opening the initial page" in message
            or "target page, context or browser has been closed" in message
            or "browser has been closed" in message
        )

    def _should_retry_browser_startup(self, run: DemoRunState, exc: Exception) -> bool:
        if run.current_step > 0:
            return False
        message = str(exc).lower()
        return (
            "browser page crashed while waiting for the page to finish loading" in message
            or "browser page crashed while opening the initial page" in message
            or "target page, context or browser has been closed" in message
            or "browser has been closed" in message
            or "target crashed" in message
            or "received signal" in message
        )

    async def _resolve_execution_plan(
        self,
        run: DemoRunState,
        *,
        goal: str,
        ignore_stored_plan: bool = False,
    ) -> list[BrowserPlanStep]:
        if run.execution_mode == "browser_agent":
            await self._append_log(
                run,
                "info",
                "Skipping plan generation because browser-agent mode can execute directly from the live page state.",
            )
            return []

        plan_record = await asyncio.to_thread(self._store.get_run_plan_record, run.run_id)
        if plan_record is not None and plan_record.execution_plan and not ignore_stored_plan:
            run.planner_provider = plan_record.planner_provider
            run.planner_model = plan_record.planner_model
            steps = self._coerce_plan_steps(plan_record.execution_plan)
            provider_label = plan_record.planner_provider or "unknown"
            model_label = plan_record.planner_model or "unknown"
            await self._append_log(
                run,
                "info",
                f"Using stored execution plan with {len(steps)} steps from {provider_label}/{model_label}.",
            )
            return steps

        if plan_record is not None:
            try:
                planning_started_at = perf_counter()
                await self._append_log(
                    run,
                    "info",
                    "Generating the execution plan.",
                    metadata={"event": "phase", "phase": "planning", "status": "started"},
                )
                generated = await self.run_with_budget(
                    run,
                    phase="planning",
                    operation=lambda: asyncio.to_thread(
                        self._planner.build_plan,
                        site_url=plan_record.site_url,
                        goal=goal,
                        overrides=PlannerOverrides(
                            provider=run.planner_provider,
                            model=run.planner_model,
                            api_key=run.planner_api_key,
                        ),
                    ),
                )
            except FileNotFoundError:
                generated = None
            except ValueError as exc:
                await self._append_log(run, "warning", f"Planner skipped: {exc}")
                generated = None

            if generated is not None:
                if not ignore_stored_plan and goal == plan_record.goal:
                    await asyncio.to_thread(
                        self._store.save_execution_plan,
                        run_id=run.run_id,
                        provider=generated.provider,
                        model=generated.model,
                        generated_at=datetime.fromisoformat(generated.generated_at),
                        steps=generated.steps,
                    )
                run.planner_provider = generated.provider
                run.planner_model = generated.model
                steps = self._coerce_plan_steps(generated.steps)
                await self._append_log(
                    run,
                    "success",
                    f"Execution plan ready with {len(steps)} steps using {generated.provider}/{generated.model}.",
                    metadata={
                        "event": "phase",
                        "phase": "planning",
                        "status": "completed",
                        "duration_ms": max(0, int((perf_counter() - planning_started_at) * 1000)),
                    },
                )
                await self._append_log(
                    run,
                    "info",
                    (
                        f"Generated a {generated.provider}/{generated.model} execution plan with {len(steps)} steps."
                        if not ignore_stored_plan
                        else f"Generated a continuation plan with {len(steps)} steps for goal phase {run.goal_phase}."
                    ),
                )
                return steps

        await self._append_log(
            run,
            "warning",
            "No site-map plan was available. Falling back to a lightweight exploration path.",
        )
        return self._default_plan(run)

    async def _seed_plan_steps(self, run: DemoRunState, plan: list[BrowserPlanStep]) -> None:
        for index, step in enumerate(plan, start=1):
            await asyncio.to_thread(
                self._store.upsert_step,
                run_id=run.run_id,
                step_index=self._phase_step_index(run, index),
                description=step.description,
                status="pending",
            )

    async def _on_step_started(self, run: DemoRunState, index: int, step: BrowserPlanStep) -> None:
        run.status = "running"
        run.current_step = index
        run.current_step_label = step.description
        if run.execution_mode == "browser_agent":
            message = f"Goal {run.goal_phase}, decision {index}: {step.description}"
        else:
            message = f"Goal {run.goal_phase}, step {index}/{run.total_steps}: {step.description}"
        await self._append_log(run, "info", message)
        await self._persist_run_state(run)
        await asyncio.to_thread(
            self._store.upsert_step,
            run_id=run.run_id,
            step_index=self._phase_step_index(run, index),
            description=step.description,
            status="running",
        )
        await self._broadcast_snapshot(run)

    async def _on_step_completed(self, run: DemoRunState, index: int, step: BrowserPlanStep) -> None:
        if run.execution_mode == "browser_agent":
            self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
            await self._persist_run_state(run)
        await asyncio.to_thread(
            self._store.upsert_step,
            run_id=run.run_id,
            step_index=self._phase_step_index(run, index),
            description=step.description,
            status="completed",
        )
        completed_label = "decision" if run.execution_mode == "browser_agent" else "step"
        await self._append_log(run, "success", f"Goal {run.goal_phase}, {completed_label} {index} completed.")
        await self._broadcast_snapshot(run)

    async def _on_step_failed(
        self,
        run: DemoRunState,
        index: int,
        step: BrowserPlanStep,
        exc: Exception,
    ) -> None:
        run.current_step = index
        unit_label = "Decision" if run.execution_mode == "browser_agent" else "Step"
        run.current_step_label = f"{unit_label} {index} failed."
        if run.execution_mode == "browser_agent":
            next_attempts = run.recovery_attempts + 1
            self._set_recovery_state(run, state="recovering", attempts=next_attempts, last_error=str(exc))
            await self._persist_run_state(run)
        await asyncio.to_thread(
            self._store.upsert_step,
            run_id=run.run_id,
            step_index=self._phase_step_index(run, index),
            description=step.description,
            status="failed",
        )
        await self._append_log(
            run,
            "error",
            f"Goal {run.goal_phase}, step {index} failed: {exc}",
            metadata={
                "event": "failure",
                "category": self._classify_failure(str(exc)),
                "action": step.action,
                "target": step.target,
                "failure_message": str(exc),
            },
        )
        await self._broadcast_snapshot(run)

    async def _emit_runner_log(
        self,
        run: DemoRunState,
        level: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        await self._append_log(run, level, message, metadata=metadata)
        await self._broadcast_snapshot(run)

    def _coerce_plan_steps(self, raw_steps: list[dict[str, Any]]) -> list[BrowserPlanStep]:
        return [
            BrowserPlanStep(
                action=str(step.get("action", "")).strip().lower(),
                target=str(step.get("target", "")).strip(),
                description=str(step.get("description", "")).strip() or "Execute plan step.",
            )
            for step in raw_steps
            if str(step.get("action", "")).strip()
        ]

    def _default_plan(self, run: DemoRunState) -> list[BrowserPlanStep]:
        return [
            BrowserPlanStep(
                action="open",
                target=run.site_url,
                description="Open the mission site and verify the browser loads the homepage.",
            ),
            BrowserPlanStep(
                action="observe",
                target=run.site_url,
                description="Observe the landing page so the operator can confirm the initial state.",
            ),
            BrowserPlanStep(
                action="click",
                target="first-link",
                description="Follow the first internal navigation path for a lightweight exploration step.",
            ),
            BrowserPlanStep(
                action="assert",
                target=run.site_url,
                description="Confirm the run stayed on the intended site without losing context.",
            ),
        ]

    async def _check_completion_from_current_page(self, run: DemoRunState):
        runner = run.runner
        page = self._sync_active_page(run)
        if runner is None or page is None:
            return None
        return await runner.evaluate_completion(
            goal=run.goal,
            stop_condition=run.stop_condition,
        )

    async def _mark_goal_completed(
        self,
        run: DemoRunState,
        *,
        completed_steps: int | None = None,
        log_message: str | None = None,
    ) -> None:
        if run.status == "completed" and run.session_state == "goal_completed":
            return

        run.status = "completed"
        run.session_state = "goal_completed"
        if run.execution_mode != "browser_agent" and completed_steps is not None:
            run.current_step = completed_steps
            run.total_steps = completed_steps
        elif run.execution_mode == "browser_agent" and completed_steps is not None and completed_steps > 0:
            run.current_step = completed_steps
            run.total_steps = completed_steps
        self._set_recovery_state(run, state="idle", attempts=0)
        run.operator_handoff_reason = None
        run.operator_handoff_source = None
        run.operator_handoff_at = None
        run.current_step_label = self._goal_completed_label(run)
        run.session_expires_at = datetime.now(timezone.utc) + self._session_keepalive_window()
        await self._persist_run_state(run)
        await self._append_log(
            run,
            "success",
            log_message
            or (
                f"Goal phase {run.goal_phase} completed cleanly. "
                "The live session is still available for follow-up commands or a new goal."
            ),
        )
        await self._broadcast_snapshot(run)
        self._schedule_session_timeout(run)

    async def _attempt_structured_recovery(
        self,
        run: DemoRunState,
        decision: AgentDecision,
        exc: Exception,
    ) -> StructuredRecoveryOutcome:
        runner = run.runner
        if runner is None:
            return StructuredRecoveryOutcome(
                recovered=False,
                escalated=True,
                failure_mode="unknown",
                failure_category=self._classify_failure(str(exc)),
                playbook="generic",
                reason="Recovery could not start because the browser runner is unavailable.",
            )

        engine = StructuredRecoveryEngine(runner)

        async def recovery_log(level: str, message: str, metadata: dict[str, Any] | None = None) -> None:
            await self._emit_runner_log(run, level, message, metadata)

        async def execute_recovery() -> StructuredRecoveryOutcome:
            async with run.page_lock:
                outcome = await engine.attempt(
                    goal=run.goal,
                    stop_condition=run.stop_condition,
                    decision=decision,
                    error=exc,
                    log=recovery_log,
                    recovery_attempt=max(1, run.recovery_attempts or 1),
                )
                self._sync_active_page(run)
                return outcome

        outcome = await self.run_with_budget(run, phase="recovery", operation=execute_recovery)
        if outcome.recovered:
            self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
        elif outcome.escalated:
            self._set_recovery_state(run, state="needs_operator", attempts=max(1, run.recovery_attempts), last_error=outcome.reason)
        else:
            self._set_recovery_state(run, state="recovering", attempts=max(1, run.recovery_attempts), last_error=outcome.reason)
        await self._persist_run_state(run)
        await self._broadcast_snapshot(run)
        return outcome

    async def _wait_for_resume(self, run: DemoRunState) -> None:
        await run.pause_gate.wait()

    async def _observe_window(self) -> None:
        hold_seconds = max(0.0, self._settings.demo_step_hold_seconds)
        if hold_seconds <= 0:
            return
        await asyncio.sleep(hold_seconds)

    async def _capture_frame(self, run: DemoRunState) -> None:
        page = self._sync_active_page(run)
        if page is None:
            return

        if self._should_defer_preview_capture(run):
            issue = "Preview capture deferred until the first stable browser step on this media-heavy page."
            if issue != run.last_frame_capture_issue:
                run.last_frame_capture_issue = issue
                self._touch_run(run)
                await self._broadcast_snapshot(run)
            return

        if self._should_skip_preview_capture(run):
            return

        try:
            run.latest_frame = await page.screenshot(
                type="jpeg",
                quality=68,
                full_page=False,
                timeout=3_000,
                animations="disabled",
                caret="hide",
            )
            run.latest_frame_at = datetime.now(timezone.utc)
            self._touch_run(run)
        except Exception as exc:  # noqa: BLE001
            issue = self._normalize_frame_capture_issue(exc)
            if issue != run.last_frame_capture_issue:
                run.last_frame_capture_issue = issue
                self._touch_run(run)
                await self._append_log(run, "warning", issue)
                await self._broadcast_snapshot(run)
            return

        run.last_frame_capture_issue = None

        if not self._should_persist_frame_artifact(run):
            return

        step_index = self._phase_step_index(run, run.current_step)
        try:
            screenshot_url = await asyncio.to_thread(
                self._store.save_screenshot,
                run_id=run.run_id,
                step_index=step_index,
                image_bytes=run.latest_frame,
            )
        except Exception as exc:  # noqa: BLE001
            issue = f"Frame saved locally but persistence failed: {exc}"
            if issue != run.last_frame_capture_issue:
                run.last_frame_capture_issue = issue
                self._touch_run(run)
                await self._append_log(run, "warning", issue)
                await self._broadcast_snapshot(run)
            return

        await asyncio.to_thread(
            self._store.upsert_step,
            run_id=run.run_id,
            step_index=step_index,
            description=run.current_step_label,
            status=None,
            screenshot_url=screenshot_url,
        )
        run.last_persisted_frame_step_index = step_index
        run.last_persisted_frame_label = run.current_step_label

    def _should_skip_preview_capture(self, run: DemoRunState) -> bool:
        minimum_interval = max(0.0, self._settings.preview_capture_min_interval_seconds)
        if minimum_interval <= 0 or run.latest_frame_at is None:
            return False
        if self._should_persist_frame_artifact(run):
            return False
        age_seconds = max(
            0.0,
            (datetime.now(timezone.utc) - run.latest_frame_at).total_seconds(),
        )
        return age_seconds < minimum_interval

    def _should_persist_frame_artifact(self, run: DemoRunState) -> bool:
        if run.current_step <= 0:
            return False

        step_index = self._phase_step_index(run, run.current_step)
        return not (
            run.last_persisted_frame_step_index == step_index
            and run.last_persisted_frame_label == run.current_step_label
        )

    def _should_defer_preview_capture(self, run: DemoRunState) -> bool:
        if run.execution_mode != "browser_agent":
            return False
        if run.current_step > 0:
            return False
        candidate = getattr(run.page, "url", None) or ""
        parsed = urlparse(candidate)
        if not parsed.netloc:
            parsed = urlparse(run.site_url)
        host = parsed.netloc.lower()
        path = parsed.path.lower()
        if host.endswith(("youtube.com", "m.youtube.com")):
            return path == "/watch" or path.startswith("/watch") or path.startswith("/live") or not path
        if host.endswith("youtu.be"):
            return True
        if host.endswith(("twitch.tv", "www.twitch.tv")):
            return True
        return False

    def _normalize_frame_capture_issue(self, exc: Exception) -> str:
        message = str(exc).strip()
        lowered = message.lower()
        if "target crashed" in lowered or "page crashed" in lowered:
            return "Live preview capture failed because the browser page crashed. Continuing without a fresh frame."
        if "page closed" in lowered or "has been closed" in lowered:
            return "Live preview capture skipped because the browser page closed."
        return f"Live preview capture failed: {message}"

    async def _open_first_link(self, run: DemoRunState) -> None:
        page = self._sync_active_page(run)
        if page is None:
            return

        current_url = getattr(page, "url", "") or run.site_url
        current_host = urlparse(current_url).netloc
        links = page.locator("a[href]")
        count = await links.count()
        fallback_target: str | None = None
        for index in range(count):
            candidate = links.nth(index)
            href = await candidate.get_attribute("href")
            if not href:
                continue
            if href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:") or href.startswith("javascript:"):
                continue

            target = href if href.startswith("http") else urljoin(current_url, href)
            if fallback_target is None:
                fallback_target = target

            if href.startswith("http") and current_host and urlparse(target).netloc != current_host:
                continue

            await page.goto(target, wait_until="domcontentloaded")
            return

        if fallback_target is not None:
            await page.goto(fallback_target, wait_until="domcontentloaded")
            return

        raise ValueError("No navigable links were found on the current page.")

    async def _open_destination(self, run: DemoRunState, destination: str) -> str:
        page = self._sync_active_page(run)
        if page is None:
            raise ValueError("The page is not ready yet.")

        trimmed = destination.strip()
        if not trimmed:
            raise ValueError("Open commands need a destination.")

        if trimmed.startswith(("http://", "https://")):
            await page.goto(trimmed, wait_until="domcontentloaded")
            return f"Applied intervention: open {trimmed}."

        if self._looks_like_navigation_target(trimmed):
            base_url = getattr(page, "url", "") or run.site_url
            target = urljoin(base_url, trimmed)
            await page.goto(target, wait_until="domcontentloaded")
            return f"Applied intervention: open {target}."

        if run.runner is not None:
            await run.runner._click_target(trimmed)
            return f"Applied intervention: open {trimmed}."

        raise ValueError(f"Could not open target: {destination}")

    def _looks_like_navigation_target(self, destination: str) -> bool:
        trimmed = destination.strip()
        if not trimmed:
            return False
        if trimmed.startswith(("/", "?", "#", "./", "../")):
            return True
        if " " in trimmed:
            return False
        if trimmed.startswith(("http://", "https://")):
            return True
        if re.match(r"^[a-z]+:", trimmed, flags=re.IGNORECASE):
            return True
        return any(token in trimmed for token in {"/", ".", "="})

    async def _append_log(
        self,
        run: DemoRunState,
        level: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        log_id = uuid4().hex[:8]
        timestamp = datetime.now(timezone.utc)
        payload = dict(metadata) if metadata is not None else None
        telemetry_changed = self._apply_telemetry_event(run, payload, timestamp=timestamp, message=message)
        run.logs.append(
            RunLogEntry(
                id=log_id,
                level=level,  # type: ignore[arg-type]
                message=message,
                timestamp=format_timestamp(timestamp),
                metadata=payload,
            )
        )
        self._touch_run(run, timestamp)
        await asyncio.to_thread(
            self._store.append_log,
            log_id=log_id,
            run_id=run.run_id,
            level=level,
            message=message,
            timestamp=timestamp,
            metadata=payload,
        )
        if telemetry_changed:
            await self._persist_run_state(run)

    def _apply_telemetry_event(
        self,
        run: DemoRunState,
        metadata: dict[str, Any] | None,
        *,
        timestamp: datetime,
        message: str,
    ) -> bool:
        if metadata is None:
            return False

        event = str(metadata.get("event", "")).strip().lower()
        if not event:
            return False

        if event == "phase":
            phase = str(metadata.get("phase", "")).strip()
            status = str(metadata.get("status", "")).strip().lower()
            if not phase or status not in {"started", "completed"}:
                return False

            if status == "started":
                run.phase_started_at[phase] = timestamp
                run.telemetry.active_phase = phase
                run.telemetry.active_phase_started_at = format_timestamp(timestamp)
                return True

            duration_ms = self._coerce_duration_ms(metadata.get("duration_ms"))
            started_at = run.phase_started_at.pop(phase, None)
            if duration_ms is None and started_at is not None:
                duration_ms = max(0, int((timestamp - started_at).total_seconds() * 1000))
            if duration_ms is None:
                duration_ms = 0
            run.telemetry.phase_durations_ms[phase] = run.telemetry.phase_durations_ms.get(phase, 0) + duration_ms
            if run.telemetry.active_phase == phase:
                run.telemetry.active_phase = None
                run.telemetry.active_phase_started_at = None
            return True

        if event == "model_decision":
            latency_ms = self._coerce_duration_ms(metadata.get("latency_ms"))
            if latency_ms is None:
                return False
            count = run.telemetry.decision_count
            prior_avg = run.telemetry.avg_decision_latency_ms or 0.0
            run.telemetry.decision_count = count + 1
            run.telemetry.avg_decision_latency_ms = round(((prior_avg * count) + latency_ms) / (count + 1), 1)
            run.telemetry.last_decision_latency_ms = latency_ms
            run.telemetry.last_decision_action = self._string_or_none(metadata.get("action"))
            run.telemetry.last_decision_target = self._string_or_none(metadata.get("target"))
            return True

        if event == "selector_resolution":
            intent = self._string_or_none(metadata.get("intent"))
            selector = self._string_or_none(metadata.get("selector"))
            strategy = self._string_or_none(metadata.get("strategy"))
            target = self._string_or_none(metadata.get("target"))
            fallback_depth = self._coerce_duration_ms(metadata.get("fallback_depth"))
            attempted_selectors = metadata.get("attempted_selectors")
            selected_result = self._string_or_none(metadata.get("selected_result"))
            submitted_raw = metadata.get("submitted")
            submitted = submitted_raw if isinstance(submitted_raw, bool) else None
            if (
                intent is None
                and selector is None
                and strategy is None
                and target is None
                and fallback_depth is None
                and not isinstance(attempted_selectors, list)
                and selected_result is None
                and submitted is None
            ):
                return False
            if intent is not None:
                run.telemetry.last_action_intent = intent
            if selector is not None:
                run.telemetry.last_resolved_selector = selector
            if strategy is not None:
                run.telemetry.last_selector_strategy = strategy
            if target is not None:
                run.telemetry.last_decision_target = target
            if fallback_depth is not None:
                run.telemetry.last_fallback_depth = fallback_depth
            if isinstance(attempted_selectors, list):
                run.telemetry.last_attempted_selectors = [
                    value for value in (self._string_or_none(item) for item in attempted_selectors) if value is not None
                ]
            if submitted is not None:
                run.telemetry.last_submission_used = submitted
            if selected_result is not None:
                run.telemetry.last_selected_result = selected_result
            return True

        if event == "recovery":
            status = self._string_or_none(metadata.get("status"))
            failure_mode = self._string_or_none(metadata.get("failure_mode"))
            strategy = self._string_or_none(metadata.get("strategy"))
            playbook = self._string_or_none(metadata.get("playbook"))
            reason = self._string_or_none(metadata.get("reason"))
            recovery_attempt = self._coerce_duration_ms(metadata.get("recovery_attempt"))
            if (
                status is None
                and failure_mode is None
                and strategy is None
                and playbook is None
                and reason is None
            ):
                return False

            if status == "attempting":
                run.telemetry.recovery_count += 1
            if failure_mode is not None:
                run.telemetry.last_recovery_mode = failure_mode
            if strategy is not None:
                run.telemetry.last_recovery_strategy = strategy
            if playbook is not None:
                run.telemetry.last_recovery_playbook = playbook
            if status is not None:
                run.telemetry.last_recovery_status = status
            if reason is not None:
                run.telemetry.last_recovery_reason = reason

            attempts = max(run.recovery_attempts, recovery_attempt or run.recovery_attempts or 1)
            if status in {"classified", "attempting", "failed"}:
                self._set_recovery_state(run, state="recovering", attempts=attempts, last_error=reason or message)
            elif status == "applied":
                self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
            elif status == "escalated":
                self._set_recovery_state(run, state="needs_operator", attempts=attempts, last_error=reason or message)
            return True

        if event == "stop_condition":
            status = str(metadata.get("status", "")).strip().lower()
            if status not in {"matched", "not_matched", "error"}:
                return False
            run.telemetry.stop_condition_checks += 1
            if status == "matched":
                run.telemetry.stop_condition_matches += 1
            run.telemetry.last_stop_condition_status = status  # type: ignore[assignment]
            run.telemetry.last_stop_condition_reason = self._string_or_none(metadata.get("reason"))
            return True

        if event == "failure":
            category = self._normalize_failure_category(metadata.get("category"), message)
            run.telemetry.failure_counts[category] = run.telemetry.failure_counts.get(category, 0) + 1
            run.telemetry.last_failure_category = category  # type: ignore[assignment]
            run.telemetry.last_failure_message = self._string_or_none(metadata.get("failure_message")) or message
            return True

        return False

    def _coerce_duration_ms(self, raw: Any) -> int | None:
        if raw is None:
            return None
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            return max(0, raw)
        if isinstance(raw, float):
            return max(0, int(raw))
        if isinstance(raw, str) and raw.strip().isdigit():
            return max(0, int(raw.strip()))
        return None

    def _string_or_none(self, raw: Any) -> str | None:
        if raw is None:
            return None
        value = str(raw).strip()
        return value or None

    def _normalize_failure_category(self, raw: Any, message: str) -> RunFailureCategory:
        candidate = self._string_or_none(raw)
        if candidate in {
            "action_failed",
            "affordance_miss",
            "budget_exhausted",
            "hidden_element",
            "model_error",
            "navigation_mismatch",
            "page_not_ready",
            "timeout",
            "unknown",
        }:
            return candidate  # type: ignore[return-value]
        return self._classify_failure(message)

    def _classify_failure(self, message: str) -> RunFailureCategory:
        lowered = message.strip().lower()
        if not lowered:
            return "unknown"
        if "time limit" in lowered or "decision budget" in lowered or "budget" in lowered:
            return "budget_exhausted"
        if "timeout" in lowered or "timed out" in lowered:
            return "timeout"
        if "rejected the browser-agent request" in lowered or "rejected the request" in lowered:
            return "model_error"
        if "page is not ready" in lowered or "waiting for the page" in lowered or "page body is empty" in lowered:
            return "page_not_ready"
        if "expected hostname" in lowered or "expected path" in lowered or "navigation" in lowered:
            return "navigation_mismatch"
        if "not visible" in lowered or "hidden" in lowered or "disabled" in lowered:
            return "hidden_element"
        if (
            "could not click target" in lowered
            or "could not type into target" in lowered
            or "no visible, editable fields" in lowered
            or "no internal links" in lowered
            or "click target is empty" in lowered
            or "type target is empty" in lowered
        ):
            return "affordance_miss"
        if "failed" in lowered or "blocked" in lowered:
            return "action_failed"
        return "unknown"

    async def _broadcast_snapshot(self, run: DemoRunState) -> None:
        if not self._connections.get(run.run_id):
            return
        self._advance_control_sequence(run)
        self._renew_control_lease(run)
        payload = SnapshotEnvelope(
            payload=run.snapshot(screenshot_interval_seconds=self._settings.screenshot_interval_seconds)
        ).model_dump()
        await self._broadcast(run.run_id, payload)

    async def _broadcast(self, run_id: str, payload: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for socket in self._connections.get(run_id, set()):
            try:
                await socket.send_json(payload)
            except Exception:  # noqa: BLE001
                stale.append(socket)

        for socket in stale:
            self._connections[run_id].discard(socket)

    def _control_lease_window(self) -> timedelta:
        return timedelta(seconds=max(5, self._settings.control_lease_ttl_seconds))

    def _ensure_control_lease(
        self,
        run: DemoRunState,
        *,
        rotate: bool = False,
        timestamp: datetime | None = None,
    ) -> None:
        if run.session_state == "ended":
            self._clear_control_lease(run)
            return

        if rotate or not run.lease_id:
            run.lease_id = uuid4().hex
            run.processed_request_acks.clear()
            run.processed_request_order.clear()

        run.heartbeat_interval_ms = self._settings.control_heartbeat_interval_ms
        self._renew_control_lease(run, timestamp=timestamp)

    def _renew_control_lease(self, run: DemoRunState, *, timestamp: datetime | None = None) -> None:
        if run.session_state == "ended":
            self._clear_control_lease(run)
            return

        if not run.lease_id:
            run.lease_id = uuid4().hex

        current_time = timestamp or datetime.now(timezone.utc)
        if run.last_heartbeat_at is not None:
            run.telemetry.lease_renewal_count += 1
        run.last_heartbeat_at = current_time
        run.lease_expires_at = current_time + self._control_lease_window()
        run.heartbeat_interval_ms = self._settings.control_heartbeat_interval_ms
        self._touch_run(run, current_time)

    def _clear_control_lease(self, run: DemoRunState) -> None:
        run.lease_id = None
        run.lease_expires_at = None
        run.last_heartbeat_at = None
        run.processed_request_acks.clear()
        run.processed_request_order.clear()

    def _advance_control_sequence(self, run: DemoRunState) -> None:
        run.sequence_number += 1
        run.telemetry.control_sequence_number = run.sequence_number

    def _decorate_control_ack(self, run: DemoRunState, ack: InterventionAck) -> InterventionAck:
        return ack.model_copy(
            update={
                "lease_id": run.lease_id,
                "lease_expires_at": run.lease_expires_at.isoformat() if run.lease_expires_at is not None else None,
                "sequence_number": run.sequence_number,
            }
        )

    def _lookup_processed_request_ack(
        self,
        run: DemoRunState,
        request_id: str | None,
    ) -> InterventionAck | None:
        if not request_id:
            return None
        return run.processed_request_acks.get(request_id)

    def _cache_processed_request_ack(
        self,
        run: DemoRunState,
        *,
        request_id: str | None,
        ack: InterventionAck,
    ) -> None:
        if not request_id:
            return

        run.processed_request_acks[request_id] = ack.model_copy(deep=True)
        run.processed_request_order = [item for item in run.processed_request_order if item != request_id]
        run.processed_request_order.append(request_id)
        while len(run.processed_request_order) > 64:
            stale_request_id = run.processed_request_order.pop(0)
            run.processed_request_acks.pop(stale_request_id, None)

    def _phase_step_index(self, run: DemoRunState, index: int) -> int:
        return max(0, index) + run.step_index_offset

    def _session_keepalive_window(self) -> timedelta:
        return timedelta(seconds=max(5, self._settings.completed_session_keepalive_seconds))

    def _goal_completed_label(self, run: DemoRunState) -> str:
        base = (run.stop_condition or "Run completed cleanly.").strip()
        if base and not base.endswith("."):
            base = f"{base}."
        keepalive_seconds = int(self._session_keepalive_window().total_seconds())
        return f"{base} Keep steering or send a new goal while this session stays live for about {keepalive_seconds}s."

    async def _cancel_session_timeout(self, run: DemoRunState) -> None:
        task = run.session_timeout_task
        if task is None:
            return
        if task is asyncio.current_task():
            run.session_timeout_task = None
            return
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        run.session_timeout_task = None

    def _schedule_session_timeout(self, run: DemoRunState) -> None:
        if run.session_state != "goal_completed":
            return
        task = run.session_timeout_task
        if task is not None and not task.done():
            task.cancel()
        run.session_expires_at = datetime.now(timezone.utc) + self._session_keepalive_window()
        run.session_timeout_task = asyncio.create_task(
            self._expire_session_after_timeout(
                run_id=run.run_id,
                goal_phase=run.goal_phase,
                delay_seconds=int(self._session_keepalive_window().total_seconds()),
            )
        )

    async def _expire_session_after_timeout(self, *, run_id: str, goal_phase: int, delay_seconds: int) -> None:
        try:
            await asyncio.sleep(delay_seconds)
        except asyncio.CancelledError:
            return

        run = self.get_run(run_id)
        if run is None:
            return
        if run.goal_phase != goal_phase or run.session_state != "goal_completed":
            return

        await self._append_log(
            run,
            "warning",
            f"The live session closed after {delay_seconds}s without a follow-up goal or operator command.",
        )
        await self._end_session(
            run,
            status="completed",
            label="Initial goal completed. The live session expired after inactivity.",
            log_level=None,
            log_message=None,
            record_stopped_step=False,
        )

    async def _stop_or_end_session(self, run: DemoRunState) -> InterventionAck:
        if run.session_state == "ended":
            return InterventionAck(message="The live session is already closed.", status="noop")

        if run.status == "completed" and run.session_state == "goal_completed":
            await self._end_session(
                run,
                status="completed",
                label="Initial goal completed. Live session ended by operator.",
                log_level="warning",
                log_message="Live session ended by operator after goal completion.",
                record_stopped_step=False,
            )
            return InterventionAck(message="Live session ended.", status="completed")

        await self._end_session(
            run,
            status="stopped",
            label="Stopped by operator.",
            log_level="warning",
            log_message="Stopped by operator.",
            record_stopped_step=True,
        )
        return InterventionAck(message="Run stopped.", status="completed")

    async def _record_operator_note(self, run: DemoRunState, *, note: str) -> InterventionAck:
        message = note.strip()
        if not message:
            return InterventionAck(message="Operator note was empty.", status="noop")

        run.operator_note = message
        self._touch_run(run)
        await self._append_log(
            run,
            "info",
            f"Operator note: {message}",
            metadata={"event": "operator_note"},
        )
        await self._persist_run_state(run)
        await self._broadcast_snapshot(run)
        return InterventionAck(message=f"Operator note recorded: {message}", status="completed")

    async def _begin_operator_takeover(
        self,
        run: DemoRunState,
        *,
        note: str | None,
        source: str,
        reason: str | None = None,
    ) -> InterventionAck:
        await self._cancel_session_timeout(run)
        if run.session_state == "ended":
            return InterventionAck(
                message="The live session has already ended. Start another run to take over the browser.",
                status="rejected",
            )

        if note:
            run.operator_note = note.strip()
        if reason:
            run.operator_handoff_reason = reason.strip()
        elif note:
            run.operator_handoff_reason = note.strip()
        run.operator_handoff_source = source
        run.operator_handoff_at = datetime.now(timezone.utc)
        run.pause_gate.clear()
        run.status = "paused"
        run.session_state = "live"
        run.session_expires_at = None
        run.current_step_label = (
            "Operator is in control of the browser."
            if run.execution_mode == "browser_agent"
            else "Operator paused the live browser session."
        )
        self._set_recovery_state(run, state="operator_active", attempts=0, last_error=run.operator_handoff_reason)
        await self._persist_run_state(run)
        await self._append_log(
            run,
            "warning",
            (
                f"Operator takeover started ({source}). {run.operator_handoff_reason}"
                if run.operator_handoff_reason
                else f"Operator takeover started ({source})."
            ),
            metadata={
                "event": "operator_handoff",
                "status": "active",
                "source": source,
                "reason": run.operator_handoff_reason,
            },
        )
        if run.page is not None:
            async with run.page_lock:
                await self._focus_run_page(run)
                await self._capture_frame(run)
        await self._broadcast_snapshot(run)
        return InterventionAck(message="Operator takeover is active.", status="completed")

    async def _enter_operator_handoff(
        self,
        run: DemoRunState,
        *,
        reason: str,
        source: str,
    ) -> None:
        await self._cancel_session_timeout(run)
        run.pause_gate.clear()
        run.status = "paused"
        run.session_state = "live"
        run.session_expires_at = None
        run.operator_handoff_reason = reason.strip()
        run.operator_handoff_source = source
        run.operator_handoff_at = datetime.now(timezone.utc)
        run.current_step_label = "Waiting for operator takeover on the current page."
        self._set_recovery_state(
            run,
            state="needs_operator",
            attempts=max(1, run.recovery_attempts or 1),
            last_error=run.operator_handoff_reason,
        )
        await self._persist_run_state(run)
        await self._append_log(
            run,
            "warning",
            reason,
            metadata={
                "event": "operator_handoff",
                "status": "requested",
                "source": source,
                "reason": reason,
            },
        )
        if run.page is not None:
            async with run.page_lock:
                await self._focus_run_page(run)
                await self._capture_frame(run)
        await self._broadcast_snapshot(run)

    async def _return_to_agent(self, run: DemoRunState, *, note: str | None) -> InterventionAck:
        if run.execution_mode != "browser_agent":
            return InterventionAck(
                message="Return-to-agent is only available for browser-agent runs.",
                status="rejected",
            )
        if run.session_state == "ended":
            return InterventionAck(
                message="The live session has already ended. Start another run to resume the agent.",
                status="rejected",
            )
        if run.runner is None or self._sync_active_page(run) is None:
            return InterventionAck(message="The browser page is not ready yet.", status="noop")

        if note:
            run.operator_note = note.strip()

        async with run.page_lock:
            chokepoint = await run.runner.detect_operator_chokepoint()
            if chokepoint is not None:
                await self._capture_frame(run)
                await self._broadcast_snapshot(run)
                return InterventionAck(
                    message="The current page still shows a checkpoint. Finish the human step before returning to the agent.",
                    status="rejected",
                )
            await self._capture_frame(run)

        self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
        run.operator_handoff_reason = None
        run.operator_handoff_source = None
        run.operator_handoff_at = None

        if run.task is not None and not run.task.done():
            run.pause_gate.set()
            run.status = "running"
            run.current_step_label = "Returning control to the browser agent."
            await self._persist_run_state(run)
            await self._append_log(
                run,
                "success",
                "Operator returned control to the browser agent.",
                metadata={"event": "operator_handoff", "status": "returned", "resume_mode": "resume"},
            )
            await self._broadcast_snapshot(run)
            return InterventionAck(message="Returned control to the browser agent.", status="completed")

        await self._cancel_session_timeout(run)
        run.pause_gate.set()
        run.status = "queued"
        run.session_state = "live"
        run.session_expires_at = None
        run.current_step_label = "Re-entering browser-agent mode from the current page."
        await self._persist_run_state(run)
        await self._append_log(
            run,
            "success",
            "Operator returned control to the browser agent. Resuming from the current page state.",
            metadata={"event": "operator_handoff", "status": "returned", "resume_mode": "restart"},
        )
        await self._broadcast_snapshot(run)
        self._launch_run_task(run, start_from_current_page=True, ignore_stored_plan=True, reset_budget=False)
        return InterventionAck(message="Browser agent is resuming from the current page.", status="completed")

    async def _end_session(
        self,
        run: DemoRunState,
        *,
        status: str,
        label: str,
        log_level: str | None,
        log_message: str | None,
        record_stopped_step: bool,
    ) -> None:
        await self._cancel_session_timeout(run)
        run.pause_gate.set()
        active_label = run.current_step_label
        run.status = status
        run.session_state = "ended"
        run.session_expires_at = None
        self._clear_control_lease(run)
        run.current_step_label = label
        self._set_recovery_state(run, state="operator_active", attempts=0)
        if record_stopped_step and run.current_step > 0:
            await asyncio.to_thread(
                self._store.upsert_step,
                run_id=run.run_id,
                step_index=self._phase_step_index(run, run.current_step),
                description=active_label,
                status="stopped",
            )
        await self._persist_run_state(run, ended=True)
        if log_level is not None and log_message is not None:
            await self._append_log(run, log_level, log_message)
        await self._broadcast_snapshot(run)
        if run.task is not None and not run.task.done():
            run.task.cancel()
        else:
            await self._shutdown_browser(run)

    async def _continue_with_new_goal(
        self,
        run: DemoRunState,
        *,
        goal: str,
        stop_condition: str | None,
    ) -> InterventionAck:
        if run.task is not None and not run.task.done():
            return InterventionAck(
                message="The current goal phase is still running. Wait for it to finish before continuing.",
                status="rejected",
            )

        await self._cancel_session_timeout(run)
        completed_steps = max(run.current_step, run.total_steps)
        if completed_steps > 0:
            run.step_index_offset += completed_steps
        run.goal_phase += 1
        run.goal = goal
        run.stop_condition = stop_condition or "Stop when the follow-up goal is complete."
        run.status = "queued"
        run.session_state = "live"
        run.session_expires_at = None
        run.current_step = 0
        run.total_steps = 0
        run.current_step_label = "Planning the follow-up goal from the current page."
        self._set_recovery_state(run, state="idle", attempts=0, clear_last_error=True)
        run.operator_handoff_reason = None
        run.operator_handoff_source = None
        run.operator_handoff_at = None
        await self._persist_run_state(run)
        await self._append_log(run, "info", f"Starting goal phase {run.goal_phase}: {goal}")
        await self._broadcast_snapshot(run)
        self._launch_run_task(run, start_from_current_page=True, ignore_stored_plan=True)
        return InterventionAck(
            message=f"Continuing with goal phase {run.goal_phase}: {goal}",
            status="completed",
        )

    def _adapt_plan_for_current_page(
        self,
        run: DemoRunState,
        plan: list[BrowserPlanStep],
    ) -> list[BrowserPlanStep]:
        page = self._sync_active_page(run)
        if not plan or page is None:
            return plan

        current_url = getattr(page, "url", "").rstrip("/") or run.site_url.rstrip("/")
        adjusted: list[BrowserPlanStep] = []
        replaced_initial_open = False
        for index, step in enumerate(plan):
            if (
                index == 0
                and step.action in {"open", "navigate"}
                and self._resolve_plan_target(run, step.target).rstrip("/") == run.site_url.rstrip("/")
            ):
                adjusted.append(
                    BrowserPlanStep(
                        action="observe",
                        target=current_url,
                        description="Observe the current page before continuing from the live browser state.",
                    )
                )
                replaced_initial_open = True
                continue
            adjusted.append(step)

        return adjusted if replaced_initial_open else plan

    def _resolve_plan_target(self, run: DemoRunState, target: str) -> str:
        candidate = target.strip() or run.site_url
        if candidate.startswith(("http://", "https://")):
            return candidate
        return urljoin(run.site_url.rstrip("/") + "/", candidate.lstrip("/"))

    async def _shutdown_browser(self, run: DemoRunState) -> None:
        if run.runner is not None:
            await run.runner.stop()
        else:
            if run.page is not None:
                await run.page.close()
            if run.context is not None:
                await run.context.close()
            if run.browser is not None:
                await run.browser.close()
            if run.playwright is not None:
                await run.playwright.stop()

        run.runner = None
        run.page = None
        run.context = None
        run.browser = None
        run.playwright = None
        if run.session_state == "ended":
            self._clear_control_lease(run)

    def _sync_active_page(self, run: DemoRunState):
        runner = run.runner
        runner_page = getattr(runner, "page", None) if runner is not None else None
        if runner_page is not None:
            try:
                if runner_page.is_closed():
                    runner_page = None
            except Exception:  # noqa: BLE001
                pass

        if runner_page is not None and runner_page is not run.page:
            run.page = runner_page
            run.context = getattr(runner, "context", run.context)
            run.browser = getattr(runner, "browser", run.browser)
            run.playwright = getattr(runner, "playwright", run.playwright)

        if run.page is not None:
            try:
                if run.page.is_closed():
                    run.page = None
            except Exception:  # noqa: BLE001
                pass

        return run.page

    async def _focus_run_page(self, run: DemoRunState) -> None:
        page = self._sync_active_page(run)
        if page is None:
            return

        focus_method = getattr(page, "bring_to_front", None)
        if not callable(focus_method):
            return

        try:
            await focus_method()
        except Exception:  # noqa: BLE001
            return

    async def _persist_run_state(self, run: DemoRunState, *, ended: bool = False) -> None:
        self._sync_budget_telemetry(run)
        await asyncio.to_thread(
            self._store.sync_run_state,
            run_id=run.run_id,
            status=run.status,
            current_step=run.current_step,
            total_steps=run.total_steps,
            current_step_label=run.current_step_label,
            telemetry_summary=run.telemetry.model_dump(mode="json"),
            ended_at=datetime.now(timezone.utc) if ended else None,
        )

    async def _persist_intervention(self, run: DemoRunState, command: str, response: str) -> None:
        self._remember_intervention(run, command=command, response=response)
        await asyncio.to_thread(
            self._store.record_intervention,
            run_id=run.run_id,
            command=command,
            response=response,
        )

    def _remember_intervention(self, run: DemoRunState, *, command: str, response: str) -> None:
        action = None
        try:
            candidate = NormalizedIntervention.from_legacy_command(command)
            if candidate.action != "raw":
                action = candidate.action
        except Exception:  # noqa: BLE001
            action = None

        timestamp = datetime.now(timezone.utc)
        run.recent_interventions.append(
            RunInterventionSummary(
                command=command,
                response=response,
                timestamp=format_timestamp(timestamp),
                status=derive_intervention_status(response),
                action=action,
            )
        )
        run.recent_interventions = run.recent_interventions[-8:]
        self._touch_run(run, timestamp)

    def _touch_run(self, run: DemoRunState, timestamp: datetime | None = None) -> None:
        run.updated_at = timestamp or datetime.now(timezone.utc)

    def _set_recovery_state(
        self,
        run: DemoRunState,
        *,
        state: RecoveryState,
        attempts: int | None = None,
        last_error: str | None = None,
        clear_last_error: bool = False,
    ) -> None:
        previous_state = run.recovery_state
        if previous_state == "idle" and state in {"recovering", "needs_operator", "operator_active"}:
            run.phase_started_at["recovery"] = datetime.now(timezone.utc)
        elif previous_state != "idle" and state == "idle":
            started_at = run.phase_started_at.pop("recovery", None)
            if started_at is not None:
                elapsed_ms = max(0, int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000))
                run.telemetry.phase_durations_ms["recovery"] = (
                    run.telemetry.phase_durations_ms.get("recovery", 0) + elapsed_ms
                )
        run.recovery_state = state
        if attempts is not None:
            run.recovery_attempts = attempts
        if clear_last_error:
            run.last_agent_error = None
        elif last_error is not None:
            run.last_agent_error = last_error
        self._touch_run(run)

    def _unsupported_goal_reason(
        self,
        run: DemoRunState,
        plan: list[BrowserPlanStep],
    ) -> str | None:
        if run.execution_mode == "browser_agent":
            return None
        if (run.planner_provider or "heuristic").lower() != "heuristic":
            return None

        goal_text = f"{run.goal} {run.stop_condition} {run.credentials_hint or ''}".lower()
        if not any(token in goal_text for token in {"google", "oauth", "social login", "sign in with google"}):
            return None

        if any(step.action == "click" and "google" in step.target.lower() for step in plan):
            return None

        return (
            "This run needs a Google or OAuth login path, but the current planner is still in "
            "generic form mode. Enable an LLM planner and add a site-specific click step first."
        )

    def _build_agent_config(self, run: DemoRunState) -> BrowserAgentConfig:
        provider = (run.planner_provider or self._settings.planner_provider).lower()
        if provider == "heuristic":
            raise ValueError("Browser-agent mode requires a model-backed planner provider.")

        env_key_name = "OPENAI_API_KEY" if provider == "openai" else "ANTHROPIC_API_KEY"
        api_key = run.planner_api_key or os.environ.get(env_key_name)
        if not api_key:
            raise ValueError(
                f"No API key was provided for {provider}. Supply one in the mission form or set {env_key_name}."
            )

        return BrowserAgentConfig(
            provider=provider,
            model=run.planner_model or self._settings.planner_model,
            api_key=api_key,
            max_steps=run.max_agent_steps,
        )

    def _parse_click_coordinates(self, command: str) -> tuple[int, int]:
        match = re.match(r"^click\s+(\d+)\s*,?\s*(\d+)$", command.strip(), flags=re.IGNORECASE)
        if match is None:
            raise ValueError("Use 'click X Y' or 'click X, Y'.")

        return int(match.group(1)), int(match.group(2))

    def _parse_click_selector(self, command: str) -> str:
        match = re.match(r"^click\s+selector\s*::\s*(.+)$", command.strip(), flags=re.IGNORECASE)
        if match is None or not match.group(1).strip():
            raise ValueError("Use 'click selector :: <selector>'.")

        return match.group(1).strip()

    def _parse_scroll_amount(self, command: str) -> int:
        match = re.match(r"^scroll(?:\s+down)?\s+(-?\d+)$", command.strip(), flags=re.IGNORECASE)
        if match is None:
            raise ValueError("Use 'scroll' or 'scroll <pixels>'.")

        return int(match.group(1))

    def _parse_type_command(self, command: str) -> tuple[str, str]:
        body = command[5:].strip()
        selector, separator, text_value = body.partition("::")
        if separator == "" or not selector.strip() or not text_value.strip():
            raise ValueError("Use 'type <selector> :: <text>'.")

        return selector.strip(), text_value.strip()

    def _parse_wait_command(self, command: str) -> int:
        match = re.match(r"^wait\s+(\d+)\s*(ms|s)?$", command.strip(), flags=re.IGNORECASE)
        if match is None:
            raise ValueError("Use 'wait <duration>' such as 'wait 1500ms' or 'wait 2s'.")

        amount = int(match.group(1))
        unit = (match.group(2) or "ms").lower()
        return amount * 1000 if unit == "s" else amount

    def _parse_recovery_command(self, command: str) -> str:
        match = re.match(r"^recover\s+(.+)$", command.strip(), flags=re.IGNORECASE)
        if match is None or not match.group(1).strip():
            raise ValueError("Use 'recover <strategy>'.")

        return match.group(1).strip()

    def _parse_continue_goal_command(self, command: str) -> tuple[str, str | None]:
        match = re.match(r"^continue\s+goal\s*::\s*(.+)$", command.strip(), flags=re.IGNORECASE)
        if match is None or not match.group(1).strip():
            raise ValueError("Use 'continue goal :: <goal>'.")

        body = match.group(1).strip()
        goal_text, separator, stop_condition = body.partition("||")
        goal = goal_text.strip()
        if not goal:
            raise ValueError("Continue-goal commands require a goal.")
        if separator:
            parsed_stop_condition = stop_condition.strip() or None
            return goal, parsed_stop_condition
        return goal, None


demo_manager = DemoRunManager()
