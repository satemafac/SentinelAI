from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml

from backend.agents.discovery_agent import sanitize_site_dir_name
from backend.config import Settings, get_settings


@dataclass(slots=True)
class PlannerResult:
    provider: str
    model: str
    generated_at: str
    steps: list[dict[str, str]]


@dataclass(slots=True)
class PlannerOverrides:
    provider: str | None = None
    model: str | None = None
    api_key: str | None = None


class ExecutionPlanner:
    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def build_plan(
        self,
        *,
        site_url: str,
        goal: str,
        overrides: PlannerOverrides | None = None,
    ) -> PlannerResult:
        frontmatter, markdown = self._load_site_map(site_url)
        provider = (
            overrides.provider
            if overrides is not None and overrides.provider
            else self._settings.planner_provider
        ).lower()
        model = overrides.model if overrides is not None and overrides.model else self._settings.planner_model

        if provider == "openai":
            return self._plan_with_openai(
                site_url=site_url,
                goal=goal,
                frontmatter=frontmatter,
                markdown=markdown,
                model=model,
                api_key=overrides.api_key if overrides is not None else None,
            )
        if provider == "anthropic":
            return self._plan_with_anthropic(
                site_url=site_url,
                goal=goal,
                frontmatter=frontmatter,
                markdown=markdown,
                model=model,
                api_key=overrides.api_key if overrides is not None else None,
            )

        return self._plan_heuristically(
            site_url=site_url,
            goal=goal,
            frontmatter=frontmatter,
            model=model,
        )

    def _load_site_map(self, site_url: str) -> tuple[dict[str, Any], str]:
        hostname = sanitize_site_dir_name(urlparse(site_url).netloc or site_url)
        site_map_path = self._settings.site_maps_path / hostname / "site_map.md"
        if not site_map_path.exists():
            raise FileNotFoundError(f"Site map not found for {site_url}. Run discovery first.")

        raw = site_map_path.read_text(encoding="utf-8")
        if not raw.startswith("---"):
            raise ValueError("site_map.md is missing YAML frontmatter.")

        _, frontmatter_text, markdown = raw.split("---", 2)
        frontmatter = yaml.safe_load(frontmatter_text) or {}
        return frontmatter, markdown.strip()

    def _plan_heuristically(
        self,
        *,
        site_url: str,
        goal: str,
        frontmatter: dict[str, Any],
        model: str,
    ) -> PlannerResult:
        pages = frontmatter.get("pages", []) or []
        keywords = _goal_keywords(goal)

        homepage_target = site_url
        next_page = _best_page_target(pages, keywords) or homepage_target
        form_page = _best_form_page(pages, keywords)

        steps: list[dict[str, str]] = [
            {
                "action": "open",
                "target": homepage_target,
                "description": "Open the homepage and confirm the mission starts on the expected site.",
            }
        ]

        if next_page != homepage_target:
            steps.append(
                {
                    "action": "navigate",
                    "target": next_page,
                    "description": "Navigate toward the page that best matches the mission goal.",
                }
            )

        if form_page is not None:
            steps.append(
                {
                    "action": "observe",
                    "target": form_page["url"],
                    "description": "Inspect the form structure before interacting so the run uses the discovered page context.",
                }
            )
            steps.append(
                {
                    "action": "fill",
                    "target": form_page["url"],
                    "description": "Fill the primary form fields relevant to the mission goal.",
                }
            )

        stop_hint = "the requested stop condition" if "stop" not in goal.lower() else "the goal boundary"
        steps.append(
            {
                "action": "assert",
                "target": frontmatter.get("pages", [{}])[0].get("url", homepage_target),
                "description": f"Verify the run reaches {stop_hint} without losing the intended path.",
            }
        )

        return PlannerResult(
            provider="heuristic",
            model=model,
            generated_at=_utc_iso(),
            steps=steps,
        )

    def _plan_with_openai(
        self,
        *,
        site_url: str,
        goal: str,
        frontmatter: dict[str, Any],
        markdown: str,
        model: str,
        api_key: str | None,
    ) -> PlannerResult:
        api_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            return self._plan_heuristically(
                site_url=site_url,
                goal=goal,
                frontmatter=frontmatter,
                model=self._settings.planner_model,
            )

        prompt = _planner_prompt(goal=goal, frontmatter=frontmatter, markdown=markdown)
        response = httpx.post(
            f"{self._settings.planner_openai_base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": "Return only compact JSON with a top-level steps array. Each step must include action, target, and description.",
                    },
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=30.0,
        )
        _ensure_provider_success("OpenAI", response)
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
        steps = _extract_json_steps(content)
        return PlannerResult(
            provider="openai",
            model=model,
            generated_at=_utc_iso(),
            steps=steps,
        )

    def _plan_with_anthropic(
        self,
        *,
        site_url: str,
        goal: str,
        frontmatter: dict[str, Any],
        markdown: str,
        model: str,
        api_key: str | None,
    ) -> PlannerResult:
        api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            return self._plan_heuristically(
                site_url=site_url,
                goal=goal,
                frontmatter=frontmatter,
                model=self._settings.planner_model,
            )

        prompt = _planner_prompt(goal=goal, frontmatter=frontmatter, markdown=markdown)
        response = httpx.post(
            f"{self._settings.planner_anthropic_base_url.rstrip('/')}/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": 800,
                "messages": [{"role": "user", "content": prompt}],
                "system": "Return only compact JSON with a top-level steps array. Each step must include action, target, and description.",
            },
            timeout=30.0,
        )
        _ensure_provider_success("Anthropic", response)
        payload = response.json()
        content_blocks = payload.get("content", [])
        text = "".join(block.get("text", "") for block in content_blocks if block.get("type") == "text")
        steps = _extract_json_steps(text)
        return PlannerResult(
            provider="anthropic",
            model=model,
            generated_at=_utc_iso(),
            steps=steps,
        )


def _planner_prompt(*, goal: str, frontmatter: dict[str, Any], markdown: str) -> str:
    return (
        "Using this site metadata and site map, create a short execution plan for the mission.\n\n"
        f"Goal:\n{goal}\n\n"
        f"Frontmatter:\n{json.dumps(frontmatter, indent=2)}\n\n"
        f"Site map:\n{markdown}\n\n"
        'Return JSON in the shape {"steps":[{"action":"open|navigate|click|fill|observe|assert","target":"...","description":"..."}]}.'
    )


def _goal_keywords(goal: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", goal.lower())
    stop_words = {
        "the",
        "and",
        "with",
        "from",
        "that",
        "this",
        "when",
        "then",
        "into",
        "after",
        "before",
        "stop",
        "should",
        "visible",
    }
    return [token for token in tokens if len(token) > 2 and token not in stop_words]


def _ensure_provider_success(provider_name: str, response: httpx.Response) -> None:
    if response.status_code < 400:
        return

    detail = _provider_error_detail(response)
    if response.status_code == 429:
        retry_after = response.headers.get("retry-after")
        retry_hint = f" Retry after {retry_after} seconds." if retry_after else ""
        raise ValueError(
            f"{provider_name} returned 429 Too Many Requests. This usually means the key hit a rate limit "
            f"or the account has no available quota.{retry_hint} {detail}".strip()
        )

    if response.status_code in {401, 403}:
        raise ValueError(
            f"{provider_name} rejected the request ({response.status_code}). Check the API key, model access, "
            f"and organization permissions. {detail}".strip()
        )

    raise ValueError(
        f"{provider_name} rejected the planning request ({response.status_code}). {detail}".strip()
    )


def _provider_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()

    error_block = payload.get("error")
    if isinstance(error_block, dict):
        message = error_block.get("message")
        if isinstance(message, str):
            return message.strip()

    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail.strip()

    return response.text.strip()


def _best_page_target(pages: list[dict[str, Any]], keywords: list[str]) -> str | None:
    best_score = -1
    best_url: str | None = None
    for page in pages:
        haystack = f"{page.get('title', '')} {page.get('url', '')}".lower()
        score = sum(2 for word in keywords if word in haystack)
        score += int(page.get("form_count", 0))
        if score > best_score:
            best_score = score
            best_url = page.get("url")
    return best_url


def _best_form_page(pages: list[dict[str, Any]], keywords: list[str]) -> dict[str, Any] | None:
    candidates = [page for page in pages if int(page.get("form_count", 0)) > 0]
    if not candidates:
        return None
    best_score = -1
    best_page: dict[str, Any] | None = None
    for page in candidates:
        haystack = f"{page.get('title', '')} {page.get('url', '')}".lower()
        score = sum(2 for word in keywords if word in haystack) + int(page.get("form_count", 0))
        if score > best_score:
            best_score = score
            best_page = page
    return best_page


def _extract_json_steps(content: str) -> list[dict[str, str]]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, flags=re.DOTALL)
        if match is None:
            raise ValueError("Planner response did not contain JSON.")
        payload = json.loads(match.group(0))

    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Planner response did not contain a usable steps array.")

    normalized: list[dict[str, str]] = []
    valid_actions = {"open", "navigate", "click", "fill", "observe", "assert"}
    for item in steps:
        action = str(item.get("action", "observe")).lower()
        if action not in valid_actions:
            action = "observe"
        normalized.append(
            {
                "action": action,
                "target": str(item.get("target", "")).strip() or "current-page",
                "description": str(item.get("description", "")).strip() or "Observe the current page state.",
            }
        )
    return normalized


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
