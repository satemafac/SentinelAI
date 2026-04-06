from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.agents.discovery_agent import discover_site, store_discovery_artifacts
from backend.config import get_settings
from backend.controllers.run_orchestrator import run_orchestrator
from backend.db import get_db
from backend.models import Mission
from backend.schemas import (
    DiscoveryPageSummary,
    DiscoveryResponse,
    MissionCreateRequest,
    MissionRunRequest,
    MissionRunResponse,
    MissionSummary,
)

router = APIRouter(prefix="/api/missions", tags=["missions"])


def to_summary(mission: Mission) -> MissionSummary:
    latest_run = mission.runs[0] if mission.runs else None
    return MissionSummary(
        id=mission.id,
        site_url=mission.site_url,
        goal=mission.goal,
        stop_condition=mission.stop_condition,
        created_at=mission.created_at,
        latest_run_id=latest_run.id if latest_run else None,
        latest_run_status=latest_run.status if latest_run else None,
        run_count=len(mission.runs),
    )


@router.get("", response_model=list[MissionSummary])
def list_missions(
    limit: int = Query(default=12, ge=1, le=50),
    db: Session = Depends(get_db),
) -> list[MissionSummary]:
    missions = db.scalars(
        select(Mission)
        .options(selectinload(Mission.runs))
        .order_by(Mission.created_at.desc())
        .limit(limit)
    ).all()
    return [to_summary(mission) for mission in missions]


@router.post("", response_model=MissionSummary, status_code=status.HTTP_201_CREATED)
def create_mission(
    payload: MissionCreateRequest,
    db: Session = Depends(get_db),
) -> MissionSummary:
    mission = Mission(
        site_url=payload.site_url,
        goal=payload.goal,
        stop_condition=payload.stop_condition,
    )
    db.add(mission)
    db.commit()
    mission = db.scalar(
        select(Mission)
        .options(selectinload(Mission.runs))
        .where(Mission.id == mission.id)
    )
    if mission is None:
        raise HTTPException(status_code=500, detail="Mission could not be loaded after creation.")

    return to_summary(mission)


@router.get("/{mission_id}", response_model=MissionSummary)
def get_mission(mission_id: str, db: Session = Depends(get_db)) -> MissionSummary:
    mission = db.scalar(
        select(Mission)
        .options(selectinload(Mission.runs))
        .where(Mission.id == mission_id)
    )
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found.")

    return to_summary(mission)


@router.post("/{mission_id}/runs", response_model=MissionRunResponse, status_code=status.HTTP_201_CREATED)
async def launch_mission_run(
    mission_id: str,
    payload: MissionRunRequest | None = None,
) -> MissionRunResponse:
    run = await run_orchestrator.start_mission_run(
        mission_id=mission_id,
        credentials_hint=payload.credentials_hint if payload else None,
        planner_provider=payload.planner_provider if payload else None,
        planner_model=payload.planner_model if payload else None,
        planner_api_key=payload.planner_api_key if payload else None,
        execution_mode=payload.execution_mode if payload else None,
        max_agent_steps=payload.max_agent_steps if payload else None,
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Mission not found.")

    return MissionRunResponse(mission_id=mission_id, run_id=run.run_id, status=run.status)


@router.post("/{mission_id}/discover", response_model=DiscoveryResponse)
async def discover_mission(
    mission_id: str,
    max_pages: int = Query(default=4, ge=1, le=6),
    db: Session = Depends(get_db),
) -> DiscoveryResponse:
    mission = db.get(Mission, mission_id)
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found.")

    settings = get_settings()
    result = await asyncio.to_thread(
        discover_site,
        mission.site_url,
        max_pages=max_pages,
    )
    artifact_dir = await asyncio.to_thread(
        store_discovery_artifacts,
        result,
        output_root=settings.site_maps_path,
    )
    return DiscoveryResponse(
        mission_id=mission.id,
        site_url=mission.site_url,
        artifact_dir=str(artifact_dir),
        discovered_at=result.discovered_at,
        total_pages=len(result.pages),
        total_links=result.total_links,
        total_forms=result.total_forms,
        total_buttons=result.total_buttons,
        total_affordances=result.total_affordances,
        pages=[
            DiscoveryPageSummary(
                url=page.url,
                title=page.title,
                link_count=len(page.links),
                form_count=len(page.forms),
                button_count=len(page.buttons),
                affordance_count=len(page.affordances),
            )
            for page in result.pages
        ],
    )
