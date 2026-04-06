from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, Mock, patch

from backend.agents.planner import PlannerResult
from backend.controllers.demo_runner import DemoRunState
from backend.controllers.run_orchestrator import run_orchestrator


class RunOrchestratorTests(unittest.IsolatedAsyncioTestCase):
    def _build_run(self, *, execution_mode: str) -> DemoRunState:
        return DemoRunState(
            mission_id="mission-1",
            run_id="run-1",
            site_url="https://example.com",
            goal="Inspect the pricing comparison",
            stop_condition="Stop when the pricing comparison is visible.",
            execution_mode=execution_mode,
            planner_provider="openai" if execution_mode == "browser_agent" else "heuristic",
            planner_model="gpt-test" if execution_mode == "browser_agent" else "sentinel-heuristic-v1",
            max_agent_steps=6,
        )

    async def test_browser_agent_pipeline_skips_discovery_and_planning(self) -> None:
        run = self._build_run(execution_mode="browser_agent")

        with (
            patch("backend.controllers.run_orchestrator.demo_manager.get_run", return_value=run),
            patch("backend.controllers.run_orchestrator.demo_manager.configure_run_budget", AsyncMock()) as configure_budget,
            patch("backend.controllers.run_orchestrator.demo_manager.wait_for_resume", AsyncMock()),
            patch("backend.controllers.run_orchestrator.demo_manager.update_run_banner", AsyncMock()) as update_run_banner,
            patch("backend.controllers.run_orchestrator.demo_manager.emit_log", AsyncMock()) as emit_log,
            patch("backend.controllers.run_orchestrator.demo_manager.execute_registered_run", AsyncMock()) as execute_registered_run,
            patch("backend.controllers.run_orchestrator.discover_site") as discover_site,
            patch.object(run_orchestrator, "_site_map_exists", return_value=False),
            patch.object(run_orchestrator._planner, "build_plan") as build_plan,
        ):
            await run_orchestrator._run_pipeline(run.run_id, max_pages=4)

        configure_budget.assert_awaited_once()
        self.assertEqual(configure_budget.await_args.kwargs["phases"], ["browser_execution", "recovery"])
        discover_site.assert_not_called()
        build_plan.assert_not_called()
        execute_registered_run.assert_awaited_once_with(run.run_id, reset_budget=False)
        self.assertTrue(
            any(
                "Skipping discovery and planning" in call.args[2]
                for call in emit_log.await_args_list
            )
        )
        self.assertTrue(
            any(call.kwargs.get("total_steps") == 0 for call in update_run_banner.await_args_list)
        )

    async def test_plan_pipeline_reuses_cached_site_map_and_skips_discovery(self) -> None:
        run = self._build_run(execution_mode="plan")
        plan = PlannerResult(
            provider="heuristic",
            model="sentinel-heuristic-v1",
            generated_at="2026-03-16T00:00:00+00:00",
            steps=[
                {
                    "action": "open",
                    "target": "https://example.com",
                    "description": "Open the homepage.",
                }
            ],
        )

        async def _run_with_budget(run_state, *, phase: str, operation):
            self.assertEqual(phase, "planning")
            return await operation()

        with (
            patch("backend.controllers.run_orchestrator.demo_manager.get_run", return_value=run),
            patch("backend.controllers.run_orchestrator.demo_manager.configure_run_budget", AsyncMock()) as configure_budget,
            patch("backend.controllers.run_orchestrator.demo_manager.wait_for_resume", AsyncMock()),
            patch("backend.controllers.run_orchestrator.demo_manager.update_run_banner", AsyncMock()),
            patch("backend.controllers.run_orchestrator.demo_manager.emit_log", AsyncMock()) as emit_log,
            patch("backend.controllers.run_orchestrator.demo_manager.execute_registered_run", AsyncMock()) as execute_registered_run,
            patch("backend.controllers.run_orchestrator.demo_manager.run_with_budget", AsyncMock(side_effect=_run_with_budget)),
            patch("backend.controllers.run_orchestrator.discover_site") as discover_site,
            patch.object(run_orchestrator, "_site_map_exists", return_value=True),
            patch.object(run_orchestrator._planner, "build_plan", return_value=plan) as build_plan,
            patch.object(run_orchestrator._store, "save_execution_plan", Mock()) as save_execution_plan,
        ):
            await run_orchestrator._run_pipeline(run.run_id, max_pages=4)

        configure_budget.assert_awaited_once()
        self.assertEqual(configure_budget.await_args.kwargs["phases"], ["planning", "browser_execution", "recovery"])
        discover_site.assert_not_called()
        build_plan.assert_called_once()
        self.assertTrue(save_execution_plan.called)
        execute_registered_run.assert_awaited_once_with(run.run_id, reset_budget=False)
        self.assertTrue(
            any(
                "Reusing cached site-map artifacts" in call.args[2]
                for call in emit_log.await_args_list
            )
        )


if __name__ == "__main__":
    unittest.main()
