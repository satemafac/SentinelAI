from __future__ import annotations

import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from backend.agents.browser_agent import BrowserAgentConfig
from backend.browser.playwright_runner import (
    BrowserPlanStep,
    BrowserRunCallbacks,
    OperatorChokepoint,
    OperatorInterventionRequired,
)
from backend.controllers.demo_runner import DemoRunManager, DemoRunState
from backend.schemas import InterventionAck


class _FakeMouse:
    def __init__(self) -> None:
        self.wheels: list[tuple[int, int]] = []

    async def wheel(self, x_pos: int, y_pos: int) -> None:
        self.wheels.append((x_pos, y_pos))


class _FakePage:
    def __init__(self, *, screenshot_error: Exception | None = None, screenshot_bytes: bytes = b"frame") -> None:
        self._screenshot_error = screenshot_error
        self._screenshot_bytes = screenshot_bytes
        self.calls: list[dict[str, object]] = []
        self.goto_calls: list[tuple[str, str | None]] = []
        self.mouse = _FakeMouse()
        self.url = "https://example.com"
        self.closed = False
        self.bring_to_front_calls = 0

    async def screenshot(self, **kwargs):
        self.calls.append(kwargs)
        if self._screenshot_error is not None:
            raise self._screenshot_error
        return self._screenshot_bytes

    def is_closed(self) -> bool:
        return self.closed

    async def close(self) -> None:
        self.closed = True

    async def bring_to_front(self) -> None:
        self.bring_to_front_calls += 1

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        self.goto_calls.append((url, wait_until))
        self.url = url


class _FakeRunner:
    def __init__(self, page: _FakePage | None = None) -> None:
        self.clicked_targets: list[str] = []
        self.page = page
        self.context = None
        self.browser = None
        self.playwright = None
        self.detected_chokepoint = None

    async def _click_target(self, target: str) -> None:
        self.clicked_targets.append(target)

    async def detect_operator_chokepoint(self):
        return self.detected_chokepoint


class _FakeStore:
    def __init__(self) -> None:
        self.saved: list[tuple[str, int, bytes]] = []
        self.updated_steps: list[tuple[str, int, str | None]] = []
        self.interventions: list[tuple[str, str, str]] = []
        self.synced: list[tuple[str, str, int, int, str]] = []
        self.appended_logs: list[tuple[str, str, str, dict[str, object] | None]] = []

    def save_screenshot(self, *, run_id: str, step_index: int, image_bytes: bytes) -> str:
        self.saved.append((run_id, step_index, image_bytes))
        return f"/tmp/{run_id}-{step_index}.jpg"

    def upsert_step(
        self,
        *,
        run_id: str,
        step_index: int,
        description: str,
        status: str | None = None,
        screenshot_url: str | None = None,
    ) -> None:
        self.updated_steps.append((run_id, step_index, screenshot_url))

    def record_intervention(self, *, run_id: str, command: str, response: str) -> None:
        self.interventions.append((run_id, command, response))

    def sync_run_state(
        self,
        *,
        run_id: str,
        status: str,
        current_step: int,
        total_steps: int,
        current_step_label: str,
        telemetry_summary=None,
        ended_at=None,
    ) -> None:
        self.synced.append((run_id, status, current_step, total_steps, current_step_label))

    def append_log(
        self,
        *,
        log_id: str,
        run_id: str,
        level: str,
        message: str,
        timestamp,
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.appended_logs.append((run_id, level, message, metadata))


class _TestDemoRunManager(DemoRunManager):
    def __init__(self) -> None:
        super().__init__()
        self._store = _FakeStore()
        self.logged: list[tuple[str, str]] = []
        self.broadcasts = 0

    async def _append_log(
        self,
        run: DemoRunState,
        level: str,
        message: str,
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.logged.append((level, message))

    async def _broadcast_snapshot(self, run: DemoRunState) -> None:
        self.broadcasts += 1


class _TelemetryDemoRunManager(DemoRunManager):
    def __init__(self) -> None:
        super().__init__()
        self._store = _FakeStore()
        self.broadcasts = 0

    async def _broadcast_snapshot(self, run: DemoRunState) -> None:
        self.broadcasts += 1


class DemoRunManagerFrameCaptureTests(unittest.IsolatedAsyncioTestCase):
    def _build_run(self, page: _FakePage) -> DemoRunState:
        return DemoRunState(
            mission_id="mission-1",
            run_id="run-1",
            site_url="https://example.com",
            goal="Goal",
            stop_condition="Stop",
            page=page,  # type: ignore[arg-type]
        )

    async def test_capture_frame_logs_warning_instead_of_raising_on_crash(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage(screenshot_error=RuntimeError("Page.screenshot: Target crashed")))

        await manager._capture_frame(run)

        self.assertEqual(
            manager.logged,
            [
                (
                    "warning",
                    "Live preview capture failed because the browser page crashed. Continuing without a fresh frame.",
                )
            ],
        )
        self.assertEqual(manager.broadcasts, 1)
        self.assertEqual(run.latest_frame, None)

    async def test_capture_frame_deduplicates_repeated_failures(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage(screenshot_error=RuntimeError("Page.screenshot: Target crashed")))

        await manager._capture_frame(run)
        await manager._capture_frame(run)

        self.assertEqual(len(manager.logged), 1)
        self.assertEqual(manager.broadcasts, 1)

    async def test_capture_frame_uses_lightweight_screenshot_options(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage(screenshot_bytes=b"jpeg-bytes")
        run = self._build_run(page)
        run.current_step = 2
        run.current_step_label = "Step 2"

        await manager._capture_frame(run)

        self.assertEqual(run.latest_frame, b"jpeg-bytes")
        self.assertEqual(
            page.calls,
            [
                {
                    "type": "jpeg",
                    "quality": 68,
                    "full_page": False,
                    "timeout": 3_000,
                    "animations": "disabled",
                    "caret": "hide",
                }
            ],
        )
        self.assertEqual(manager._store.saved, [("run-1", 2, b"jpeg-bytes")])

    async def test_capture_frame_persists_artifact_only_once_per_step(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage(screenshot_bytes=b"jpeg-bytes")
        run = self._build_run(page)
        run.current_step = 2
        run.current_step_label = "Step 2"

        await manager._capture_frame(run)
        await manager._capture_frame(run)

        self.assertEqual(manager._store.saved, [("run-1", 2, b"jpeg-bytes")])
        self.assertEqual(manager._store.updated_steps, [("run-1", 2, "/tmp/run-1-2.jpg")])
        self.assertEqual(len(page.calls), 1)

    async def test_capture_frame_defers_preview_on_media_heavy_page_before_first_step(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage(screenshot_bytes=b"jpeg-bytes")
        page.url = "about:blank"
        run = self._build_run(page)
        run.site_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk"
        run.execution_mode = "browser_agent"
        run.current_step = 0

        await manager._capture_frame(run)

        self.assertEqual(page.calls, [])
        self.assertEqual(
            run.last_frame_capture_issue,
            "Preview capture deferred until the first stable browser step on this media-heavy page.",
        )
        self.assertEqual(manager.broadcasts, 1)

    async def test_capture_frame_uses_runner_active_page_after_tab_handoff(self) -> None:
        manager = _TestDemoRunManager()
        original_page = _FakePage(screenshot_bytes=b"old-frame")
        active_page = _FakePage(screenshot_bytes=b"new-frame")
        run = self._build_run(original_page)
        run.runner = _FakeRunner(page=active_page)  # type: ignore[assignment]
        run.current_step = 1

        await manager._capture_frame(run)

        self.assertIs(run.page, active_page)
        self.assertEqual(run.latest_frame, b"new-frame")
        self.assertEqual(original_page.calls, [])
        self.assertEqual(len(active_page.calls), 1)

    async def test_start_browser_session_retries_with_safe_launch_when_bootstrap_fails(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"

        class _RunnerDouble:
            def __init__(self, *, start_error: Exception | None = None) -> None:
                self.start = AsyncMock(side_effect=start_error)
                self.stop = AsyncMock()
                self.playwright = None
                self.browser = None
                self.context = None
                self.page = _FakePage()
                self.browser_channel = "chromium"

        first_runner = _RunnerDouble(
            start_error=RuntimeError(
                "BrowserContext.new_page: Target page, context or browser has been closed"
            )
        )
        second_runner = _RunnerDouble()

        with (
            patch(
                "backend.controllers.demo_runner.PlaywrightPlanRunner",
                side_effect=[first_runner, second_runner],
            ) as runner_cls,
            patch.object(manager, "_shutdown_browser", AsyncMock()) as shutdown_browser,
            patch.object(manager, "_capture_frame", AsyncMock()) as capture_frame,
        ):
            await manager._start_browser_session(run, capture_initial_frame=True)

        self.assertIs(run.runner, second_runner)
        self.assertEqual(runner_cls.call_args_list[0].kwargs["safe_launch"], False)
        self.assertEqual(runner_cls.call_args_list[1].kwargs["safe_launch"], True)
        shutdown_browser.assert_awaited_once_with(run)
        capture_frame.assert_awaited_once()
        self.assertTrue(
            any(
                "Browser bootstrap became unstable" in message
                for level, message in manager.logged
                if level == "warning"
            )
        )

    async def test_snapshot_marks_preview_stale_when_frame_age_grows(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage(screenshot_bytes=b"jpeg-bytes"))

        await manager._capture_frame(run)
        run.latest_frame_at = run.latest_frame_at - timedelta(seconds=5)  # type: ignore[operator]

        snapshot = run.snapshot(screenshot_interval_seconds=manager._settings.screenshot_interval_seconds)

        self.assertEqual(snapshot.stream_status, "stale")
        self.assertTrue(snapshot.stream_available)
        self.assertIsNotNone(snapshot.stream_age_seconds)

    async def test_persist_intervention_tracks_recent_history_status_and_action(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())

        await manager._persist_intervention(run, "pause", "Run paused.")

        self.assertEqual(len(run.recent_interventions), 1)
        self.assertEqual(run.recent_interventions[0].status, "completed")
        self.assertEqual(run.recent_interventions[0].action, "pause")
        self.assertEqual(manager._store.interventions, [("run-1", "pause", "Run paused.")])

    async def test_finalize_socket_intervention_caches_request_ack_for_replay(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        manager._runs[run.run_id] = run
        manager._ensure_control_lease(run, rotate=True)

        ack = manager.finalize_socket_intervention(
            run.run_id,
            request_id="rq-1",
            ack=InterventionAck(message="Run paused."),
        )
        replayed = await manager.prepare_socket_intervention(
            run.run_id,
            request_id="rq-1",
            lease_id=run.lease_id,
        )

        self.assertEqual(ack.request_id, "rq-1")
        self.assertEqual(ack.lease_id, run.lease_id)
        self.assertEqual(ack.sequence_number, run.sequence_number)
        self.assertIsNotNone(replayed)
        self.assertTrue(replayed.replayed)
        self.assertEqual(replayed.message, "Run paused.")
        self.assertEqual(run.telemetry.duplicate_request_count, 1)

    async def test_prepare_socket_intervention_rejects_stale_lease(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        manager._runs[run.run_id] = run
        manager._ensure_control_lease(run, rotate=True)

        ack = await manager.prepare_socket_intervention(
            run.run_id,
            request_id="rq-stale",
            lease_id="older-lease",
        )

        self.assertIsNotNone(ack)
        self.assertEqual(ack.status, "rejected")
        self.assertEqual(ack.request_id, "rq-stale")
        self.assertEqual(ack.lease_id, run.lease_id)
        self.assertEqual(run.telemetry.stale_intervention_rejections, 1)

    async def test_browser_agent_failure_updates_recovery_state_until_next_success(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"
        step = BrowserPlanStep(action="click", target="Continue", description="Click Continue")

        await manager._on_step_failed(run, 1, step, RuntimeError("button missing"))

        self.assertEqual(run.recovery_state, "recovering")
        self.assertEqual(run.recovery_attempts, 1)
        self.assertEqual(run.last_agent_error, "button missing")

        await manager._on_step_completed(run, 2, step)

        self.assertEqual(run.recovery_state, "idle")
        self.assertEqual(run.recovery_attempts, 0)
        self.assertIsNone(run.last_agent_error)

    async def test_browser_agent_restarts_browser_once_after_initial_page_crash(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"

        async def _noop(*args, **kwargs) -> None:
            return None

        callbacks = BrowserRunCallbacks(
            on_step_started=_noop,
            on_step_completed=_noop,
            on_step_failed=_noop,
            on_recovery=_noop,
            on_log=_noop,
            on_capture_frame=_noop,
            on_wait_for_resume=_noop,
            on_observe_window=_noop,
        )

        initial_crash = RuntimeError(
            "The browser page crashed while waiting for the page to finish loading. The page was likely still rendering or became unstable."
        )
        with (
            patch.object(
                manager,
                "_execute_browser_agent_once",
                AsyncMock(side_effect=[initial_crash, 0]),
            ) as execute_once,
            patch.object(manager, "_shutdown_browser", AsyncMock()) as shutdown_browser,
            patch.object(manager, "_start_browser_session", AsyncMock()) as start_browser_session,
        ):
            completed_steps = await manager._run_browser_agent_with_restart(
                run,
                callbacks=callbacks,
                agent_config=BrowserAgentConfig(
                    provider="openai",
                    model="gpt-test",
                    api_key="test-key",
                    max_steps=4,
                ),
                start_from_current_page=False,
            )

        self.assertEqual(completed_steps, 0)
        self.assertEqual(execute_once.await_count, 2)
        shutdown_browser.assert_awaited_once_with(run)
        start_browser_session.assert_awaited_once_with(run, capture_initial_frame=True, safe_launch=True)

    async def test_browser_agent_restarts_when_browser_context_closes_before_first_step(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"

        async def _noop(*args, **kwargs) -> None:
            return None

        callbacks = BrowserRunCallbacks(
            on_step_started=_noop,
            on_step_completed=_noop,
            on_step_failed=_noop,
            on_recovery=_noop,
            on_log=_noop,
            on_capture_frame=_noop,
            on_wait_for_resume=_noop,
            on_observe_window=_noop,
        )

        context_closed = RuntimeError("BrowserContext.new_page: Target page, context or browser has been closed")
        with (
            patch.object(
                manager,
                "_execute_browser_agent_once",
                AsyncMock(side_effect=[context_closed, 0]),
            ) as execute_once,
            patch.object(manager, "_shutdown_browser", AsyncMock()) as shutdown_browser,
            patch.object(manager, "_start_browser_session", AsyncMock()) as start_browser_session,
        ):
            completed_steps = await manager._run_browser_agent_with_restart(
                run,
                callbacks=callbacks,
                agent_config=BrowserAgentConfig(
                    provider="openai",
                    model="gpt-test",
                    api_key="test-key",
                    max_steps=4,
                ),
                start_from_current_page=False,
            )

        self.assertEqual(completed_steps, 0)
        self.assertEqual(execute_once.await_count, 2)
        shutdown_browser.assert_awaited_once_with(run)
        start_browser_session.assert_awaited_once_with(run, capture_initial_frame=True, safe_launch=True)
        self.assertTrue(
            any(
                "safer browser launch profile" in message
                for level, message in manager.logged
                if level == "warning"
            )
        )

    async def test_browser_agent_chokepoint_enters_operator_handoff_instead_of_failing(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"

        async def _noop(*args, **kwargs) -> None:
            return None

        callbacks = BrowserRunCallbacks(
            on_step_started=_noop,
            on_step_completed=_noop,
            on_step_failed=_noop,
            on_recovery=_noop,
            on_log=_noop,
            on_capture_frame=_noop,
            on_wait_for_resume=_noop,
            on_observe_window=_noop,
        )

        with patch.object(
            manager,
            "_execute_browser_agent_once",
            AsyncMock(
                side_effect=OperatorInterventionRequired(
                    OperatorChokepoint(
                        kind="datadome",
                        summary="Blocked by an anti-bot challenge page. Handing off to the operator.",
                        source="body",
                    )
                )
            ),
        ):
            completed_steps = await manager._run_browser_agent_with_restart(
                run,
                callbacks=callbacks,
                agent_config=BrowserAgentConfig(
                    provider="openai",
                    model="gpt-test",
                    api_key="test-key",
                    max_steps=4,
                ),
                start_from_current_page=False,
            )

        self.assertEqual(completed_steps, 0)
        self.assertEqual(run.status, "paused")
        self.assertEqual(run.recovery_state, "needs_operator")
        self.assertEqual(run.operator_handoff_source, "challenge:datadome")

    async def test_snapshot_exposes_goal_completed_session_state(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.status = "completed"
        run.session_state = "goal_completed"
        run.goal_phase = 2
        run.session_expires_at = run.updated_at + timedelta(seconds=90)

        snapshot = run.snapshot(screenshot_interval_seconds=manager._settings.screenshot_interval_seconds)

        self.assertEqual(snapshot.session_state, "goal_completed")
        self.assertEqual(snapshot.goal_phase, 2)
        self.assertIsNotNone(snapshot.session_expires_at)

    async def test_append_log_tracks_phase_and_failure_telemetry(self) -> None:
        manager = _TelemetryDemoRunManager()
        run = self._build_run(_FakePage())

        await manager._append_log(
            run,
            "info",
            "Starting discovery phase.",
            metadata={"event": "phase", "phase": "discovery", "status": "started"},
        )
        await manager._append_log(
            run,
            "success",
            "Discovery captured 4 pages.",
            metadata={"event": "phase", "phase": "discovery", "status": "completed", "duration_ms": 1250},
        )
        await manager._append_log(
            run,
            "error",
            "Run failed: Could not click target: Search anything on Sui",
            metadata={"event": "failure", "category": "affordance_miss"},
        )

        self.assertEqual(run.telemetry.phase_durations_ms["discovery"], 1250)
        self.assertIsNone(run.telemetry.active_phase)
        self.assertEqual(run.telemetry.failure_counts["affordance_miss"], 1)
        self.assertEqual(run.telemetry.last_failure_category, "affordance_miss")
        self.assertEqual(manager._store.appended_logs[-1][3], {"event": "failure", "category": "affordance_miss"})
        self.assertGreaterEqual(len(manager._store.synced), 3)

    async def test_snapshot_exposes_decision_and_stop_condition_telemetry(self) -> None:
        manager = _TelemetryDemoRunManager()
        run = self._build_run(_FakePage())

        await manager._append_log(
            run,
            "info",
            "Decision 1 selected click.",
            metadata={
                "event": "model_decision",
                "latency_ms": 180,
                "action": "click",
                "target": "Search anything on Sui",
            },
        )
        await manager._append_log(
            run,
            "info",
            "Resolved click target.",
            metadata={
                "event": "selector_resolution",
                "intent": "search",
                "selector": "div.searchButton_button__3TIGs",
                "strategy": "pseudo_button_text",
                "fallback_depth": 2,
                "attempted_selectors": [
                    "div.searchButton_button__3TIGs",
                    'input[placeholder=\"Search anything on Sui\"]',
                ],
                "submitted": True,
                "selected_result": "0xdde1086c98c6023db8e3d8267992e4c9aeba3d0271f6bac85dc2f6daa8301c77",
            },
        )
        await manager._append_log(
            run,
            "info",
            "Stop condition still pending after step 1.",
            metadata={"event": "stop_condition", "status": "not_matched", "reason": "condition_not_met"},
        )

        snapshot = run.snapshot(screenshot_interval_seconds=manager._settings.screenshot_interval_seconds)

        self.assertEqual(snapshot.telemetry.decision_count, 1)
        self.assertEqual(snapshot.telemetry.last_decision_latency_ms, 180)
        self.assertEqual(snapshot.telemetry.last_action_intent, "search")
        self.assertEqual(snapshot.telemetry.last_selector_strategy, "pseudo_button_text")
        self.assertEqual(snapshot.telemetry.last_fallback_depth, 2)
        self.assertEqual(
            snapshot.telemetry.last_attempted_selectors,
            [
                "div.searchButton_button__3TIGs",
                'input[placeholder=\"Search anything on Sui\"]',
            ],
        )
        self.assertTrue(snapshot.telemetry.last_submission_used)
        self.assertEqual(
            snapshot.telemetry.last_selected_result,
            "0xdde1086c98c6023db8e3d8267992e4c9aeba3d0271f6bac85dc2f6daa8301c77",
        )
        self.assertEqual(snapshot.telemetry.stop_condition_checks, 1)
        self.assertEqual(snapshot.telemetry.last_stop_condition_status, "not_matched")

    async def test_configure_run_budget_exposes_budget_summary_in_snapshot(self) -> None:
        manager = _TelemetryDemoRunManager()
        run = self._build_run(_FakePage())

        await manager.configure_run_budget(
            run,
            phases=["planning", "browser_execution", "recovery"],
        )

        snapshot = run.snapshot(screenshot_interval_seconds=manager._settings.screenshot_interval_seconds)

        self.assertIsNotNone(snapshot.telemetry.total_budget_ms)
        self.assertIsNotNone(snapshot.telemetry.remaining_budget_ms)
        self.assertIsNotNone(snapshot.telemetry.recovery_reserve_ms)
        self.assertEqual(
            set(snapshot.telemetry.phase_budgets_ms),
            {"planning", "browser_execution", "recovery"},
        )
        self.assertLessEqual(snapshot.telemetry.remaining_budget_ms or 0, snapshot.telemetry.total_budget_ms or 0)
        self.assertEqual(
            snapshot.telemetry.remaining_recovery_reserve_ms,
            snapshot.telemetry.recovery_reserve_ms,
        )

    async def test_append_log_tracks_recovery_telemetry_and_state(self) -> None:
        manager = _TelemetryDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"
        run.recovery_attempts = 1
        run.last_agent_error = "button missing"

        await manager._append_log(
            run,
            "warning",
            "Recovery classified the failed click action as affordance_miss using the explorer_search playbook.",
            metadata={
                "event": "recovery",
                "status": "attempting",
                "failure_mode": "affordance_miss",
                "playbook": "explorer_search",
                "strategy": "known_direct_route",
                "reason": "The mission includes an on-chain identifier that maps cleanly to a known explorer route.",
                "recovery_attempt": 1,
            },
        )

        self.assertEqual(run.telemetry.recovery_count, 1)
        self.assertEqual(run.telemetry.last_recovery_mode, "affordance_miss")
        self.assertEqual(run.telemetry.last_recovery_playbook, "explorer_search")
        self.assertEqual(run.telemetry.last_recovery_strategy, "known_direct_route")
        self.assertEqual(run.recovery_state, "recovering")

        await manager._append_log(
            run,
            "success",
            "Recovery applied known_direct_route via the explorer_search playbook and will continue from the updated page state.",
            metadata={
                "event": "recovery",
                "status": "applied",
                "failure_mode": "affordance_miss",
                "playbook": "explorer_search",
                "strategy": "known_direct_route",
                "reason": "Known explorer route opened successfully.",
                "recovery_attempt": 1,
            },
        )

        self.assertEqual(run.recovery_state, "idle")
        self.assertEqual(run.recovery_attempts, 0)
        self.assertIsNone(run.last_agent_error)

    async def test_completed_session_still_accepts_manual_scroll_commands(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage()
        run = self._build_run(page)
        run.status = "completed"
        run.session_state = "goal_completed"
        manager._runs[run.run_id] = run

        ack = await manager.handle_intervention(run.run_id, "scroll 400")

        self.assertEqual(ack.status, "completed")
        self.assertEqual(page.mouse.wheels, [(0, 400)])
        self.assertEqual(run.session_state, "goal_completed")

    async def test_continue_goal_advances_phase_and_relaunches_runner(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.status = "completed"
        run.session_state = "goal_completed"
        run.current_step = 2
        run.total_steps = 2
        manager._runs[run.run_id] = run

        with patch.object(manager, "_launch_run_task") as launch_run_task:
            ack = await manager.handle_intervention(run.run_id, "continue goal :: Check the pricing section")

        self.assertEqual(ack.status, "completed")
        self.assertEqual(run.goal_phase, 2)
        self.assertEqual(run.step_index_offset, 2)
        self.assertEqual(run.goal, "Check the pricing section")
        self.assertEqual(run.status, "queued")
        self.assertEqual(run.session_state, "live")
        launch_run_task.assert_called_once_with(run, start_from_current_page=True, ignore_stored_plan=True)

    async def test_operator_takeover_marks_run_paused_and_operator_active(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage()
        run = self._build_run(page)
        run.execution_mode = "browser_agent"
        manager._runs[run.run_id] = run

        ack = await manager.handle_intervention(
            run.run_id,
            "operator takeover :: Solve the checkpoint manually",
        )

        self.assertEqual(ack.status, "completed")
        self.assertEqual(run.status, "paused")
        self.assertEqual(run.recovery_state, "operator_active")
        self.assertEqual(run.operator_handoff_reason, "Solve the checkpoint manually")
        self.assertEqual(run.operator_handoff_source, "manual")
        self.assertEqual(page.bring_to_front_calls, 1)

    async def test_return_to_agent_relaunches_browser_agent_from_current_page(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"
        run.status = "paused"
        run.recovery_state = "operator_active"
        run.runner = _FakeRunner(page=run.page)  # type: ignore[assignment]
        manager._runs[run.run_id] = run

        with patch.object(manager, "_launch_run_task") as launch_run_task:
            ack = await manager.handle_intervention(run.run_id, "return to agent :: challenge cleared")

        self.assertEqual(ack.status, "completed")
        self.assertEqual(run.status, "queued")
        self.assertEqual(run.recovery_state, "idle")
        self.assertEqual(run.operator_handoff_reason, None)
        self.assertEqual(run.operator_note, "challenge cleared")
        launch_run_task.assert_called_once_with(
            run,
            start_from_current_page=True,
            ignore_stored_plan=True,
            reset_budget=False,
        )

    async def test_return_to_agent_rejects_when_checkpoint_still_visible(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.execution_mode = "browser_agent"
        run.status = "paused"
        run.recovery_state = "operator_active"
        runner = _FakeRunner(page=run.page)
        runner.detected_chokepoint = object()
        run.runner = runner  # type: ignore[assignment]
        manager._runs[run.run_id] = run

        with patch.object(manager, "_launch_run_task") as launch_run_task:
            ack = await manager.handle_intervention(run.run_id, "return to agent")

        self.assertEqual(ack.status, "rejected")
        self.assertEqual(run.status, "paused")
        launch_run_task.assert_not_called()

    async def test_stop_after_completion_ends_session_without_rewriting_status(self) -> None:
        manager = _TestDemoRunManager()
        run = self._build_run(_FakePage())
        run.status = "completed"
        run.session_state = "goal_completed"
        manager._runs[run.run_id] = run

        with patch.object(manager, "_shutdown_browser", AsyncMock()) as shutdown_browser:
            ack = await manager.handle_intervention(run.run_id, "stop")

        self.assertEqual(ack.message, "Live session ended.")
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.session_state, "ended")
        shutdown_browser.assert_awaited_once_with(run)

    async def test_open_relative_target_uses_current_page_url_not_mission_url(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage()
        page.url = "https://link.lofigirl.com/m/music"
        run = self._build_run(page)
        run.site_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk"
        run.status = "completed"
        run.session_state = "goal_completed"
        manager._runs[run.run_id] = run

        ack = await manager.handle_intervention(run.run_id, "open /spotify")

        self.assertEqual(ack.status, "completed")
        self.assertEqual(page.goto_calls, [("https://link.lofigirl.com/spotify", "domcontentloaded")])

    async def test_open_label_target_clicks_on_current_page_instead_of_navigating_from_mission_origin(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage()
        page.url = "https://link.lofigirl.com/m/music"
        run = self._build_run(page)
        run.site_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk"
        run.status = "completed"
        run.session_state = "goal_completed"
        run.runner = _FakeRunner()  # type: ignore[assignment]
        manager._runs[run.run_id] = run

        ack = await manager.handle_intervention(run.run_id, "open spotify link")

        self.assertEqual(ack.status, "completed")
        self.assertEqual(page.goto_calls, [])
        self.assertEqual(run.runner.clicked_targets, ["spotify link"])  # type: ignore[attr-defined]

    async def test_click_label_target_uses_semantic_click_instead_of_coordinate_parser(self) -> None:
        manager = _TestDemoRunManager()
        page = _FakePage()
        page.url = "https://link.lofigirl.com/m/music"
        run = self._build_run(page)
        run.status = "completed"
        run.session_state = "goal_completed"
        run.runner = _FakeRunner()  # type: ignore[assignment]
        manager._runs[run.run_id] = run

        ack = await manager.handle_intervention(run.run_id, "click the spotify list")

        self.assertEqual(ack.status, "completed")
        self.assertEqual(page.goto_calls, [])
        self.assertEqual(run.runner.clicked_targets, ["the spotify list"])  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
