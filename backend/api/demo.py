from fastapi import APIRouter

from backend.config import get_settings
from backend.controllers.demo_runner import demo_manager
from backend.schemas import DemoStartRequest, DemoStartResponse

router = APIRouter(tags=["demo"])


@router.get("/api/health")
async def healthcheck():
    settings = get_settings()
    return {
        "ok": True,
        "app": settings.app_name,
    }


@router.post("/api/demo/start", response_model=DemoStartResponse)
async def start_demo(payload: DemoStartRequest) -> DemoStartResponse:
    run = await demo_manager.create_run(
        site_url=payload.site_url,
        goal=payload.goal,
        stop_condition=payload.stop_condition,
        credentials_hint=payload.credentials_hint,
    )
    return DemoStartResponse(run_id=run.run_id, status=run.status)
