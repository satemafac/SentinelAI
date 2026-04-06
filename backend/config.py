from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Sentinel QA"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    frontend_origin: str = "http://127.0.0.1:3000"
    demo_target_url: str = "https://example.com"
    demo_max_steps: int = 4
    demo_max_runtime_seconds: int = 90
    demo_step_hold_seconds: float = 0.35
    completed_session_keepalive_seconds: int = 180
    browser_channel: str = "chromium"
    browser_profile_mode: str = "managed"
    browser_cdp_url: str | None = None
    browser_snapshot_limit: int = 12
    browser_snapshot_overlay_limit: int = 4
    browser_wait_timeout_ms: int = 8000
    browser_ssrf_protection_enabled: bool = True
    planner_provider: str = "heuristic"
    planner_model: str = "sentinel-heuristic-v1"
    planner_openai_base_url: str = "https://api.openai.com/v1"
    planner_anthropic_base_url: str = "https://api.anthropic.com/v1"
    discovery_max_pages: int = 4
    screenshot_interval_seconds: float = 0.6
    preview_capture_min_interval_seconds: float = 0.25
    stream_boundary: str = "frame"
    browser_agent_decision_timeout_seconds: float = 20.0
    browser_agent_response_max_tokens: int = 220
    browser_agent_prompt_body_preview_chars: int = 900
    browser_agent_history_limit: int = 6
    page_ready_cache_window_seconds: float = 0.75
    page_ready_post_load_delay_ms: int = 120
    page_ready_fallback_delay_ms: int = 600
    low_impact_page_ready_delay_ms: int = 30
    low_impact_page_ready_fallback_delay_ms: int = 120
    dynamic_affordance_probe_wait_ms: int = 400
    dynamic_affordance_reset_delay_ms: int = 75
    control_lease_ttl_seconds: int = 30
    control_heartbeat_interval_ms: int = 10_000
    database_url: str = "sqlite:///./sentinel_qa.db"
    artifacts_dir: str = "backend/artifacts"
    site_maps_dir: str = "backend/site_maps"
    storage_provider: str = "local"
    s3_bucket_name: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_public_base_url: str | None = None
    database_bootstrap: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="SENTINEL_",
        extra="ignore",
    )

    @property
    def artifacts_path(self) -> Path:
        return Path(self.artifacts_dir)

    @property
    def site_maps_path(self) -> Path:
        return Path(self.site_maps_dir)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
