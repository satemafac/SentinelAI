from __future__ import annotations

import asyncio
from datetime import datetime
from time import perf_counter
from urllib.parse import urlparse

from backend.agents.discovery_agent import discover_site, sanitize_site_dir_name, store_discovery_artifacts
from backend.agents.planner import ExecutionPlanner, PlannerOverrides
from backend.config import get_settings
from backend.controllers.run_budget import RunBudgetExceeded
from backend.db import SessionLocal
from backend.persistence import RunStore
from backend.controllers.demo_runner import DemoRunState, demo_manager


class RunOrchestrator:
    def __init__(self) -> None:
        self._settings = get_settings()
        self._planner = ExecutionPlanner(self._settings)
        self._store = RunStore(SessionLocal, self._settings.artifacts_path)

    async def start_mission_run(
        self,
        *,
        mission_id: str,
        credentials_hint: str | None = None,
        planner_provider: str | None = None,
        planner_model: str | None = None,
        planner_api_key: str | None = None,
        execution_mode: str | None = None,
        max_agent_steps: int | None = None,
        max_pages: int | None = None,
    ) -> DemoRunState | None:
        run = await demo_manager.create_run_from_mission(
            mission_id=mission_id,
            credentials_hint=credentials_hint,
            planner_provider=planner_provider,
            planner_model=planner_model,
            planner_api_key=planner_api_key,
            execution_mode=execution_mode,
            max_agent_steps=max_agent_steps,
            autostart=False,
        )
        if run is None:
            return None

        await demo_manager.update_run_banner(
            run.run_id,
            status="queued",
            current_step=0,
            total_steps=0,
            current_step_label="Queued for discovery.",
        )
        run.task = asyncio.create_task(
            self._run_pipeline(
                run.run_id,
                max_pages=max_pages or self._settings.discovery_max_pages,
            )
        )
        return run

    async def _run_pipeline(self, run_id: str, *, max_pages: int) -> None:
        run = demo_manager.get_run(run_id)
        if run is None:
            return

        try:
            cached_site_map = self._site_map_exists(run.site_url)
            discovery_needed = run.execution_mode != "browser_agent" and not cached_site_map
            pipeline_phases = ["browser_execution", "recovery"]
            if discovery_needed:
                pipeline_phases.insert(0, "discovery")
            if run.execution_mode != "browser_agent":
                pipeline_phases.insert(1 if discovery_needed else 0, "planning")
            await demo_manager.configure_run_budget(run, phases=pipeline_phases, reset=True)

            if run.execution_mode == "browser_agent":
                await demo_manager.emit_log(
                    run_id,
                    "info",
                    "Skipping discovery and planning because browser-agent mode can attempt the goal directly.",
                )
            elif cached_site_map:
                await demo_manager.emit_log(
                    run_id,
                    "info",
                    "Reusing cached site-map artifacts. Skipping discovery.",
                )

            await demo_manager.wait_for_resume(run_id)
            if discovery_needed:
                await demo_manager.update_run_banner(
                    run_id,
                    status="queued",
                    current_step=0,
                    total_steps=0,
                    current_step_label="Discovering the site structure.",
                )
                discovery_started_at = perf_counter()
                await demo_manager.emit_log(
                    run_id,
                    "info",
                    "Starting discovery phase.",
                    metadata={"event": "phase", "phase": "discovery", "status": "started"},
                )
                result = await demo_manager.run_with_budget(
                    run,
                    phase="discovery",
                    operation=lambda: asyncio.to_thread(
                        discover_site,
                        run.site_url,
                        max_pages=max_pages,
                    ),
                )
                artifact_dir = await asyncio.to_thread(
                    store_discovery_artifacts,
                    result,
                    output_root=self._settings.site_maps_path,
                )
                await demo_manager.emit_log(
                    run_id,
                    "success",
                    f"Discovery captured {len(result.pages)} pages and saved artifacts to {artifact_dir}.",
                    metadata={
                        "event": "phase",
                        "phase": "discovery",
                        "status": "completed",
                        "duration_ms": max(0, int((perf_counter() - discovery_started_at) * 1000)),
                    },
                )

            if run.execution_mode != "browser_agent":
                await demo_manager.wait_for_resume(run_id)
                await demo_manager.update_run_banner(
                    run_id,
                    status="queued",
                    current_step=0,
                    total_steps=0,
                    current_step_label="Planning the execution path.",
                )
                planning_started_at = perf_counter()
                await demo_manager.emit_log(
                    run_id,
                    "info",
                    "Generating the execution plan.",
                    metadata={"event": "phase", "phase": "planning", "status": "started"},
                )
                plan = await demo_manager.run_with_budget(
                    run,
                    phase="planning",
                    operation=lambda: asyncio.to_thread(
                        self._planner.build_plan,
                        site_url=run.site_url,
                        goal=run.goal,
                        overrides=PlannerOverrides(
                            provider=run.planner_provider,
                            model=run.planner_model,
                            api_key=run.planner_api_key,
                        ),
                    ),
                )
                await asyncio.to_thread(
                    self._store.save_execution_plan,
                    run_id=run_id,
                    provider=plan.provider,
                    model=plan.model,
                    generated_at=datetime.fromisoformat(plan.generated_at),
                    steps=plan.steps,
                )
                await demo_manager.emit_log(
                    run_id,
                    "success",
                    f"Execution plan ready with {len(plan.steps)} steps using {plan.provider}/{plan.model}.",
                    metadata={
                        "event": "phase",
                        "phase": "planning",
                        "status": "completed",
                        "duration_ms": max(0, int((perf_counter() - planning_started_at) * 1000)),
                    },
                )

            await demo_manager.wait_for_resume(run_id)
            await demo_manager.update_run_banner(
                run_id,
                status="queued",
                current_step=0,
                total_steps=len(plan.steps) if run.execution_mode != "browser_agent" else 0,
                current_step_label="Launching the browser runner.",
            )
            await demo_manager.emit_log(
                run_id,
                "info",
                "Starting browser execution.",
                metadata={"event": "phase", "phase": "browser_execution", "status": "started"},
            )
            await demo_manager.execute_registered_run(run_id, reset_budget=False)
        except asyncio.CancelledError:
            cancelled_run = demo_manager.get_run(run_id)
            if cancelled_run is not None and cancelled_run.status != "stopped":
                await demo_manager.update_run_banner(
                    run_id,
                    status="stopped",
                    current_step_label="Run cancelled before execution completed.",
                    ended=True,
                )
                await demo_manager.emit_log(run_id, "warning", "Run cancelled before execution completed.")
            raise
        except RunBudgetExceeded as exc:
            await demo_manager.update_run_banner(
                run_id,
                status="stopped",
                current_step_label=str(exc),
                ended=True,
            )
            await demo_manager.emit_log(
                run_id,
                "warning",
                str(exc),
                metadata={"event": "failure", "category": "budget_exhausted"},
            )
        except ValueError as exc:
            await demo_manager.fail_run(run_id, str(exc))
        except Exception as exc:  # noqa: BLE001
            await demo_manager.fail_run(run_id, f"Run orchestration failed: {exc}")

    def _site_map_exists(self, site_url: str) -> bool:
        hostname = sanitize_site_dir_name(urlparse(site_url).netloc or site_url)
        return (self._settings.site_maps_path / hostname / "site_map.md").exists()


run_orchestrator = RunOrchestrator()
