from __future__ import annotations

import asyncio
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from backend.agents.planner import ExecutionPlanner
from backend.config import get_settings
from backend.controllers.demo_runner import demo_manager
from backend.controllers.run_orchestrator import run_orchestrator
from backend.db import SessionLocal
from backend.persistence import RunStore
from backend.schemas import (
    InterventionAck,
    InterventionMessage,
    MissionRunRequest,
    MissionRunResponse,
    PlanResponse,
    PlanStep,
    PongEnvelope,
    RunLogsResponse,
    RunSummaryResponse,
    SnapshotEnvelope,
)

router = APIRouter(tags=["runs"])

planner = ExecutionPlanner()
run_store = RunStore(SessionLocal, get_settings().artifacts_path)


def _format_intervention_error(exc: ValidationError | ValueError) -> str:
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        if errors:
            return str(errors[0].get("msg", "Invalid intervention payload."))
        return "Invalid intervention payload."
    return str(exc) or "Invalid intervention payload."


@router.post("/api/runs/{mission_id}/start", response_model=MissionRunResponse, status_code=status.HTTP_201_CREATED)
async def start_run(
    mission_id: str,
    payload: MissionRunRequest | None = None,
    max_pages: int = Query(default=get_settings().discovery_max_pages, ge=1, le=6),
) -> MissionRunResponse:
    run = await run_orchestrator.start_mission_run(
        mission_id=mission_id,
        credentials_hint=payload.credentials_hint if payload else None,
        planner_provider=payload.planner_provider if payload else None,
        planner_model=payload.planner_model if payload else None,
        planner_api_key=payload.planner_api_key if payload else None,
        execution_mode=payload.execution_mode if payload else None,
        max_agent_steps=payload.max_agent_steps if payload else None,
        max_pages=max_pages,
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Mission not found.")

    return MissionRunResponse(mission_id=mission_id, run_id=run.run_id, status=run.status)


@router.get("/api/runs/{run_id}")
async def get_run(run_id: str):
    snapshot = await demo_manager.get_snapshot(run_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    return snapshot


@router.get("/api/runs/{run_id}/logs", response_model=RunLogsResponse)
async def get_run_logs(
    run_id: str,
    limit: int = Query(default=200, ge=1, le=500),
) -> RunLogsResponse:
    logs = await asyncio.to_thread(run_store.get_run_logs, run_id, limit=limit)
    if logs is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    return logs


@router.get("/api/runs/{run_id}/summary", response_model=RunSummaryResponse)
async def get_run_summary(run_id: str) -> RunSummaryResponse:
    summary = await asyncio.to_thread(run_store.get_run_summary, run_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    return summary


@router.get("/api/runs/{run_id}/browser-stream")
async def browser_stream(run_id: str):
    run = demo_manager.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found or no longer active.")

    settings = get_settings()
    return StreamingResponse(
        demo_manager.stream_frames(run_id),
        media_type=f"multipart/x-mixed-replace; boundary={settings.stream_boundary}",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Connection": "keep-alive",
        },
    )


@router.post("/api/runs/{run_id}/plan", response_model=PlanResponse)
async def generate_plan(run_id: str) -> PlanResponse:
    run_record = await asyncio.to_thread(run_store.get_run_plan_record, run_id)
    if run_record is None:
        raise HTTPException(status_code=404, detail="Run not found.")

    try:
        plan = await asyncio.to_thread(
            planner.build_plan,
            site_url=run_record.site_url,
            goal=run_record.goal,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    generated_at = datetime.fromisoformat(plan.generated_at)
    await asyncio.to_thread(
        run_store.save_execution_plan,
        run_id=run_id,
        provider=plan.provider,
        model=plan.model,
        generated_at=generated_at,
        steps=plan.steps,
    )
    return PlanResponse(
        run_id=run_id,
        provider=plan.provider,
        model=plan.model,
        generated_at=plan.generated_at,
        steps=[PlanStep(**step) for step in plan.steps],
    )


@router.get("/api/runs/{run_id}/plan", response_model=PlanResponse)
async def get_plan(run_id: str) -> PlanResponse:
    run_record = await asyncio.to_thread(run_store.get_run_plan_record, run_id)
    if run_record is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    if not run_record.execution_plan or run_record.plan_generated_at is None:
        raise HTTPException(status_code=404, detail="Plan not found for this run.")

    return PlanResponse(
        run_id=run_record.run_id,
        provider=run_record.planner_provider or "unknown",
        model=run_record.planner_model or "unknown",
        generated_at=run_record.plan_generated_at.isoformat(),
        steps=[PlanStep(**step) for step in run_record.execution_plan],
    )


@router.websocket("/ws/{run_id}")
async def run_socket(websocket: WebSocket, run_id: str) -> None:
    await demo_manager.register(run_id, websocket)

    try:
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                await websocket.send_json(
                    InterventionAck(message="Rejected: Socket payloads must be JSON objects.", status="rejected").model_dump()
                )
                continue

            message_type = str(payload.get("type", "")).strip().lower()
            if message_type == "ping":
                run = await demo_manager.observe_socket_heartbeat(run_id)
                await websocket.send_json(
                    PongEnvelope(
                        lease_id=run.lease_id if run is not None else None,
                        lease_expires_at=run.lease_expires_at.isoformat()
                        if run is not None and run.lease_expires_at is not None
                        else None,
                        sequence_number=run.sequence_number if run is not None else None,
                    ).model_dump()
                )
                continue

            if message_type == "resync":
                await demo_manager.observe_socket_heartbeat(run_id)
                snapshot = await demo_manager.get_snapshot(run_id)
                if snapshot is None:
                    await websocket.send_json(
                        InterventionAck(message="Rejected: Run not found.", status="rejected").model_dump()
                    )
                    continue
                await websocket.send_json(SnapshotEnvelope(payload=snapshot).model_dump())
                continue

            if message_type != "intervention":
                await websocket.send_json(
                    InterventionAck(
                        message=f"Rejected: Unsupported socket message type: {message_type or 'empty'}.",
                        status="rejected",
                    ).model_dump()
                )
                continue

            try:
                message = InterventionMessage.model_validate(payload)
                normalized = message.to_normalized_intervention()
            except (ValidationError, ValueError) as exc:
                await websocket.send_json(
                    InterventionAck(
                        message=f"Rejected: {_format_intervention_error(exc)}",
                        status="rejected",
                        request_id=str(payload.get('request_id') or '') or None,
                    ).model_dump()
                )
                continue

            ack = await demo_manager.prepare_socket_intervention(
                run_id,
                request_id=message.request_id,
                lease_id=message.lease_id,
            )
            if ack is None:
                ack = await demo_manager.handle_intervention(run_id, normalized.to_legacy_command())
                ack = demo_manager.finalize_socket_intervention(
                    run_id,
                    request_id=message.request_id,
                    ack=ack,
                )
            ack = ack.model_copy(
                update={
                    "request_id": message.request_id or ack.request_id,
                    "command": normalized.to_legacy_command(),
                    "action": normalized.action,
                }
            )
            await websocket.send_json(ack.model_dump())
    except WebSocketDisconnect:
        await demo_manager.unregister(run_id, websocket)
