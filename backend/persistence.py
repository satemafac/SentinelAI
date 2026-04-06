from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from backend.config import get_settings
from backend.models import Mission, Run, RunLog, Step, UserIntervention
from backend.schemas import (
    NormalizedIntervention,
    RunInterventionSummary,
    RunLogEntry,
    RunLogsResponse,
    RunSnapshot,
    RunStepSummary,
    RunSummaryResponse,
    RunTelemetrySummary,
    derive_intervention_status,
    format_timestamp,
)


@dataclass(slots=True)
class RunRecord:
    mission_id: str
    run_id: str


@dataclass(slots=True)
class MissionRecord:
    id: str
    site_url: str
    goal: str
    stop_condition: str


@dataclass(slots=True)
class RunPlanRecord:
    run_id: str
    mission_id: str
    site_url: str
    goal: str
    stop_condition: str
    execution_plan: list[dict[str, Any]] | None
    planner_provider: str | None
    planner_model: str | None
    plan_generated_at: datetime | None


class RunStore:
    def __init__(self, session_factory: sessionmaker[Session], artifacts_dir: Path) -> None:
        self._session_factory = session_factory
        self._artifacts_dir = artifacts_dir
        self._screenshots_dir = self._artifacts_dir / "screenshots"
        self._screenshots_dir.mkdir(parents=True, exist_ok=True)
        self._settings = get_settings()
        self._s3_client: Any | None = None

    def create_mission_run(
        self,
        *,
        mission_id: str,
        run_id: str,
        site_url: str,
        goal: str,
        stop_condition: str,
        total_steps: int,
        planner_provider: str | None = None,
        planner_model: str | None = None,
        max_agent_steps: int | None = None,
    ) -> RunRecord:
        with self._session_factory() as session:
            mission = Mission(
                id=mission_id,
                site_url=site_url,
                goal=goal,
                stop_condition=stop_condition,
            )
            run = Run(
                id=run_id,
                mission_id=mission_id,
                status="queued",
                current_step=0,
                total_steps=total_steps,
                current_step_label="Waiting for the runner",
                planner_provider=planner_provider,
                planner_model=planner_model,
                max_agent_steps=max_agent_steps,
            )
            session.add(mission)
            session.add(run)
            session.commit()
            return RunRecord(mission_id=mission.id, run_id=run.id)

    def sync_run_state(
        self,
        *,
        run_id: str,
        status: str,
        current_step: int,
        total_steps: int,
        current_step_label: str,
        telemetry_summary: dict[str, Any] | None = None,
        ended_at: datetime | None = None,
    ) -> None:
        with self._session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                return

            run.status = status
            run.current_step = current_step
            run.total_steps = total_steps
            run.current_step_label = current_step_label
            if telemetry_summary is not None:
                run.telemetry_summary = telemetry_summary
            if ended_at is not None:
                run.ended_at = ended_at
            session.commit()

    def get_mission_record(self, mission_id: str) -> MissionRecord | None:
        with self._session_factory() as session:
            mission = session.get(Mission, mission_id)
            if mission is None:
                return None

            return MissionRecord(
                id=mission.id,
                site_url=mission.site_url,
                goal=mission.goal,
                stop_condition=mission.stop_condition,
            )

    def create_run_for_mission(
        self,
        *,
        mission_id: str,
        run_id: str,
        total_steps: int,
        planner_provider: str | None = None,
        planner_model: str | None = None,
        max_agent_steps: int | None = None,
    ) -> RunRecord | None:
        with self._session_factory() as session:
            mission = session.get(Mission, mission_id)
            if mission is None:
                return None

            run = Run(
                id=run_id,
                mission_id=mission_id,
                status="queued",
                current_step=0,
                total_steps=total_steps,
                current_step_label="Waiting for the runner",
                planner_provider=planner_provider,
                planner_model=planner_model,
                max_agent_steps=max_agent_steps,
            )
            session.add(run)
            session.commit()
            return RunRecord(mission_id=mission.id, run_id=run.id)

    def get_run_plan_record(self, run_id: str) -> RunPlanRecord | None:
        with self._session_factory() as session:
            run = session.scalar(
                select(Run)
                .options(joinedload(Run.mission))
                .where(Run.id == run_id)
            )
            if run is None:
                return None

            return RunPlanRecord(
                run_id=run.id,
                mission_id=run.mission_id,
                site_url=run.mission.site_url,
                goal=run.mission.goal,
                stop_condition=run.mission.stop_condition,
                execution_plan=run.execution_plan,
                planner_provider=run.planner_provider,
                planner_model=run.planner_model,
                plan_generated_at=run.plan_generated_at,
            )

    def save_execution_plan(
        self,
        *,
        run_id: str,
        provider: str,
        model: str,
        generated_at: datetime,
        steps: list[dict[str, Any]],
    ) -> None:
        with self._session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                return

            run.execution_plan = steps
            run.planner_provider = provider
            run.planner_model = model
            run.plan_generated_at = generated_at
            session.commit()

    def upsert_step(
        self,
        *,
        run_id: str,
        step_index: int,
        description: str,
        status: str | None,
        screenshot_url: str | None = None,
    ) -> None:
        with self._session_factory() as session:
            step = session.scalar(
                select(Step).where(
                    Step.run_id == run_id,
                    Step.step_index == step_index,
                )
            )
            if step is None:
                step = Step(
                    run_id=run_id,
                    step_index=step_index,
                    step_description=description,
                    status=status or "pending",
                    screenshot_url=screenshot_url,
                )
                session.add(step)
            else:
                step.step_description = description
                if status is not None:
                    step.status = status
                if screenshot_url is not None:
                    step.screenshot_url = screenshot_url

            session.commit()

    def append_log(
        self,
        *,
        log_id: str,
        run_id: str,
        level: str,
        message: str,
        timestamp: datetime,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        with self._session_factory() as session:
            session.add(
                RunLog(
                    id=log_id,
                    run_id=run_id,
                    level=level,
                    message=message,
                    timestamp=timestamp,
                    event_metadata=metadata,
                )
            )
            session.commit()

    def record_intervention(
        self,
        *,
        run_id: str,
        command: str,
        response: str,
    ) -> None:
        with self._session_factory() as session:
            session.add(
                UserIntervention(
                    run_id=run_id,
                    command=command,
                    response=response,
                )
            )
            session.commit()

    def save_screenshot(self, *, run_id: str, step_index: int, image_bytes: bytes) -> str:
        run_dir = self._screenshots_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        file_path = run_dir / f"step-{max(step_index, 0)}.jpg"
        file_path.write_bytes(image_bytes)
        remote_url = self._upload_screenshot(run_id=run_id, step_index=step_index, image_bytes=image_bytes)
        return remote_url or str(file_path)

    def get_snapshot(self, run_id: str) -> RunSnapshot | None:
        with self._session_factory() as session:
            run = session.scalar(
                select(Run)
                .options(
                    joinedload(Run.mission),
                    selectinload(Run.logs),
                    selectinload(Run.interventions),
                )
                .where(Run.id == run_id)
            )
            if run is None:
                return None

            logs = [
                RunLogEntry(
                    id=entry.id,
                    level=entry.level,  # type: ignore[arg-type]
                    message=entry.message,
                    timestamp=format_timestamp(entry.timestamp),
                    metadata=entry.event_metadata,
                )
                for entry in run.logs[-40:]
            ]
            last_intervention = None
            if run.interventions:
                last_intervention = run.interventions[-1].command
            recent_interventions = [
                self._intervention_summary(entry.command, entry.response, entry.timestamp)
                for entry in run.interventions[-8:]
            ]
            updated_at_candidates = [run.started_at]
            if run.ended_at is not None:
                updated_at_candidates.append(run.ended_at)
            if run.logs:
                updated_at_candidates.append(run.logs[-1].timestamp)
            if run.interventions:
                updated_at_candidates.append(run.interventions[-1].timestamp)
            updated_at = max(updated_at_candidates)
            if run.ended_at is not None:
                session_state = "ended"
            elif run.status == "completed":
                session_state = "goal_completed"
            else:
                session_state = "live"
            telemetry = self._coerce_telemetry_summary(run.telemetry_summary)

            return RunSnapshot(
                mission_id=run.mission_id,
                run_id=run.id,
                site_url=run.mission.site_url,
                goal=run.mission.goal,
                stop_condition=run.mission.stop_condition,
                credentials_hint=None,
                planner_provider=run.planner_provider,
                planner_model=run.planner_model,
                execution_mode="browser_agent"
                if (run.planner_provider or "").lower() not in {"", "heuristic"}
                else "plan",
                max_agent_steps=run.max_agent_steps,
                status=run.status,
                session_state=session_state,
                goal_phase=1,
                current_step=run.current_step,
                total_steps=run.total_steps,
                current_step_label=run.current_step_label,
                logs=logs,
                updated_at=format_timestamp(updated_at),
                last_intervention=last_intervention,
                recent_interventions=recent_interventions,
                stream_status="unavailable" if run.status == "running" else "idle",
                stream_available=False,
                stream_issue="Live preview is unavailable until the browser session reconnects."
                if run.status == "running"
                else None,
                stream_age_seconds=None,
                latest_frame_at=None,
                session_expires_at=None,
                recovery_state="idle",
                recovery_attempts=0,
                last_agent_error=None,
                telemetry=telemetry,
            )

    def get_run_logs(self, run_id: str, *, limit: int = 200) -> RunLogsResponse | None:
        with self._session_factory() as session:
            run = session.get(Run, run_id)
            if run is None:
                return None

            entries = session.scalars(
                select(RunLog)
                .where(RunLog.run_id == run_id)
                .order_by(RunLog.timestamp.asc())
                .limit(limit)
            ).all()
            return RunLogsResponse(
                run_id=run_id,
                entries=[
                    RunLogEntry(
                        id=entry.id,
                        level=entry.level,  # type: ignore[arg-type]
                        message=entry.message,
                        timestamp=format_timestamp(entry.timestamp),
                        metadata=entry.event_metadata,
                    )
                    for entry in entries
                ],
            )

    def get_run_summary(self, run_id: str) -> RunSummaryResponse | None:
        with self._session_factory() as session:
            run = session.scalar(
                select(Run)
                .options(
                    joinedload(Run.mission),
                    selectinload(Run.logs),
                    selectinload(Run.steps),
                    selectinload(Run.interventions),
                )
                .where(Run.id == run_id)
            )
            if run is None:
                return None

            logs = [
                RunLogEntry(
                    id=entry.id,
                    level=entry.level,  # type: ignore[arg-type]
                    message=entry.message,
                    timestamp=format_timestamp(entry.timestamp),
                    metadata=entry.event_metadata,
                )
                for entry in run.logs
            ]
            interventions = [
                self._intervention_summary(entry.command, entry.response, entry.timestamp)
                for entry in run.interventions
            ]
            steps = [
                RunStepSummary(
                    step_index=step.step_index,
                    description=step.step_description,
                    status=step.status,
                    screenshot_url=step.screenshot_url,
                )
                for step in run.steps
            ]
            screenshots = [
                step.screenshot_url
                for step in run.steps
                if step.screenshot_url is not None
            ]
            duration_seconds: float | None = None
            if run.ended_at is not None:
                duration_seconds = (run.ended_at - run.started_at).total_seconds()
            telemetry = self._coerce_telemetry_summary(run.telemetry_summary)

            return RunSummaryResponse(
                run_id=run.id,
                mission_id=run.mission_id,
                site_url=run.mission.site_url,
                goal=run.mission.goal,
                stop_condition=run.mission.stop_condition,
                status=run.status,
                current_step=run.current_step,
                total_steps=run.total_steps,
                current_step_label=run.current_step_label,
                planner_provider=run.planner_provider,
                planner_model=run.planner_model,
                started_at=run.started_at,
                ended_at=run.ended_at,
                duration_seconds=duration_seconds,
                screenshots=screenshots,
                errors=[entry.message for entry in run.logs if entry.level == "error"],
                logs=logs,
                interventions=interventions,
                steps=steps,
                telemetry=telemetry,
            )

    def _upload_screenshot(
        self,
        *,
        run_id: str,
        step_index: int,
        image_bytes: bytes,
    ) -> str | None:
        if self._settings.storage_provider.lower() != "s3":
            return None
        if not self._settings.s3_bucket_name:
            return None

        client = self._get_s3_client()
        if client is None:
            return None

        key = f"runs/{run_id}/step-{max(step_index, 0)}.jpg"
        try:
            client.put_object(
                Bucket=self._settings.s3_bucket_name,
                Key=key,
                Body=image_bytes,
                ContentType="image/jpeg",
            )
        except Exception:  # noqa: BLE001
            return None
        if self._settings.s3_public_base_url:
            return f"{self._settings.s3_public_base_url.rstrip('/')}/{key}"
        if self._settings.s3_endpoint_url:
            endpoint = self._settings.s3_endpoint_url.rstrip("/")
            return f"{endpoint}/{self._settings.s3_bucket_name}/{key}"
        return f"s3://{self._settings.s3_bucket_name}/{key}"

    def _intervention_summary(
        self,
        command: str,
        response: str,
        timestamp: datetime,
    ) -> RunInterventionSummary:
        action = None
        try:
            normalized = NormalizedIntervention.from_legacy_command(command)
            if normalized.action != "raw":
                action = normalized.action
        except Exception:  # noqa: BLE001
            action = None

        return RunInterventionSummary(
            command=command,
            response=response,
            timestamp=format_timestamp(timestamp),
            status=derive_intervention_status(response),
            action=action,
        )

    def _get_s3_client(self) -> Any | None:
        if self._s3_client is not None:
            return self._s3_client

        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError:
            return None

        self._s3_client = boto3.client(
            "s3",
            endpoint_url=self._settings.s3_endpoint_url,
            region_name=self._settings.s3_region,
            aws_access_key_id=self._settings.s3_access_key_id,
            aws_secret_access_key=self._settings.s3_secret_access_key,
        )
        return self._s3_client

    def _coerce_telemetry_summary(self, raw: dict[str, Any] | None) -> RunTelemetrySummary:
        if raw is None:
            return RunTelemetrySummary()
        try:
            return RunTelemetrySummary.model_validate(raw)
        except Exception:  # noqa: BLE001
            return RunTelemetrySummary()
