from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import asdict, dataclass, field
from time import perf_counter
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin, urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from backend.agents.browser_agent import AgentDecision, BrowserAgent, BrowserAgentConfig
from backend.browser.ai_snapshot import PageSnapshot, SnapshotRegistry, SnapshotTarget
from backend.browser.affordance_extractor import (
    AFFORDANCE_SCAN_SCRIPT,
    ActiveOverlaySummary,
    AffordanceSummary,
    OverlayStateSummary,
    merge_affordances,
    raw_candidate_identity,
    raw_candidates_without_known,
    select_probe_candidates,
    summarize_active_overlays,
    summarize_affordances,
    summarize_overlay_state,
)
from backend.browser.intent_executors import IntentExecutionResult, IntentExecutorFactory
from backend.browser.overlay_utils import (
    overlay_dismiss_target,
    overlay_obstruction_present,
    overlay_obstruction_reduced,
)
from backend.browser.recovery_engine import StructuredRecoveryOutcome
from backend.config import get_settings


@dataclass(slots=True)
class BrowserPlanStep:
    action: str
    target: str
    description: str


@dataclass(slots=True)
class ActionResolution:
    action: str
    target: str = ""
    intent: str | None = None
    strategy: str | None = None
    selector: str | None = None
    resolved_url: str | None = None
    snapshot_ref: str | None = None
    fallback_depth: int = 0
    attempted_selectors: list[str] = field(default_factory=list)
    submitted: bool = False
    selected_result: str | None = None


@dataclass(slots=True)
class StopConditionEvaluation:
    matched: bool
    status: str
    reason: str


@dataclass(slots=True)
class OperatorChokepoint:
    kind: str
    summary: str
    source: str


class OperatorInterventionRequired(RuntimeError):
    def __init__(self, chokepoint: OperatorChokepoint) -> None:
        super().__init__(chokepoint.summary)
        self.chokepoint = chokepoint


@dataclass(slots=True)
class SuppressedOverlayTarget:
    selector: str = ""
    label: str = ""
    terms: tuple[str, ...] = ()
    remaining_decisions: int = 2


@dataclass(slots=True)
class BrowserRunCallbacks:
    on_step_started: Callable[[int, BrowserPlanStep], Awaitable[None]]
    on_step_completed: Callable[[int, BrowserPlanStep], Awaitable[None]]
    on_step_failed: Callable[[int, BrowserPlanStep, Exception], Awaitable[None]]
    on_recovery: Callable[[AgentDecision, Exception], Awaitable[StructuredRecoveryOutcome]]
    on_log: Callable[[str, str, dict[str, Any] | None], Awaitable[None]]
    on_capture_frame: Callable[[], Awaitable[None]]
    on_wait_for_resume: Callable[[], Awaitable[None]]
    on_observe_window: Callable[[], Awaitable[None]]


@dataclass(slots=True)
class BrowserSessionProfile:
    mode: str
    cdp_url: str | None = None


PAGE_READY_CHECK_SCRIPT = """
() => {
    if (!document.body) {
        return false;
    }

    const readyState = document.readyState;
    if (readyState !== "interactive" && readyState !== "complete") {
        return false;
    }

    const normalize = (value) => (value || "").replace(/\\s+/g, " ").trim();
    const bodyText = normalize(document.body.innerText);
    if (bodyText.length >= 40) {
        return true;
    }

    const mainRegion = document.querySelector("main, [role='main'], article, form");
    if (mainRegion && normalize(mainRegion.innerText).length >= 20) {
        return true;
    }
    return false;
}
"""

LOW_IMPACT_PAGE_READY_CHECK_SCRIPT = """
() => {
    if (!document.body) {
        return false;
    }

    const readyState = document.readyState;
    if (readyState !== "interactive" && readyState !== "complete") {
        return false;
    }

    const root =
        document.querySelector("ytd-watch-flexy, ytd-watch-grid, main, [role='main'], #content, body") ||
        document.body;
    const text = ((root && root.textContent) || "").replace(/\\s+/g, " ").trim();
    if (text.length >= 20) {
        return true;
    }

    return Boolean(
        document.querySelector(
            "ytd-watch-metadata, #description-inline-expander, ytd-text-inline-expander, a[href], button, [role='button']"
        )
    );
}
"""

BUTTON_LIKE_SELECTOR = "button, [role='button'], [role='tab'], a[href], tp-yt-paper-button"
CLICK_LABEL_FILLER_TOKENS = {
    "show",
    "view",
    "see",
    "click",
    "tap",
    "open",
    "the",
    "a",
    "an",
    "link",
    "button",
    "item",
    "list",
    "option",
}
COMPLETION_STOP_WORDS = {
    "the",
    "and",
    "with",
    "when",
    "then",
    "that",
    "this",
    "stop",
    "visible",
    "shown",
    "displayed",
    "present",
    "loaded",
    "open",
    "opened",
    "page",
    "link",
    "url",
    "done",
    "finish",
    "finished",
    "complete",
    "completed",
    "condition",
    "goal",
}
OVERLAY_SUPPRESSION_STOP_TOKENS = {
    "close",
    "dismiss",
    "hide",
    "collapse",
    "minimize",
    "drawer",
    "overlay",
    "panel",
    "modal",
    "dialog",
    "popup",
    "sidebar",
}
NUISANCE_OVERLAY_TOKENS = {
    "message",
    "messages",
    "chat",
    "chats",
    "notification",
    "notifications",
    "messenger",
    "inbox",
}


def _completion_candidate_phrases(text: str) -> list[str]:
    normalized = " ".join(text.split())
    if not normalized:
        return []

    candidates: list[str] = []
    for pattern in (
        r'["\']([^"\']{3,80})["\']',
        r"when\s+(?:the\s+)?(.+?)\s+(?:is|are|becomes?)\s+(?:visible|shown|displayed|present|loaded|open|available)",
        r"see\s+(?:the\s+)?(.+?)(?:\.|$)",
        r"open(?:ed)?\s+(?:the\s+)?(.+?)(?:\s+(?:link|page)|\.|$)",
    ):
        for match in re.findall(pattern, normalized, flags=re.IGNORECASE):
            phrase = " ".join(str(match).split()).strip(" .,:;")
            if phrase and phrase.lower() not in {candidate.lower() for candidate in candidates}:
                candidates.append(phrase)

    if not candidates and len(normalized) <= 80:
        candidates.append(normalized)
    return candidates


class PlaywrightPlanRunner:
    def __init__(
        self,
        *,
        site_url: str,
        screenshot_interval_seconds: float = 0.6,
        browser_channel: str | None = None,
        profile_mode: str | None = None,
        cdp_url: str | None = None,
        safe_launch: bool = False,
    ) -> None:
        self.site_url = site_url
        self.screenshot_interval_seconds = screenshot_interval_seconds
        self._settings = get_settings()
        configured_channel = browser_channel if browser_channel is not None else self._settings.browser_channel
        self.browser_channel = self._normalize_browser_channel(configured_channel)
        configured_profile_mode = profile_mode if profile_mode is not None else self._settings.browser_profile_mode
        configured_cdp_url = cdp_url if cdp_url is not None else self._settings.browser_cdp_url
        self.profile = BrowserSessionProfile(
            mode=self._normalize_profile_mode(configured_profile_mode),
            cdp_url=(configured_cdp_url or "").strip() or None,
        )
        self.safe_launch = safe_launch
        self.playwright: Playwright | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self._owns_browser = False
        self._owns_context = False
        self._owns_page = False
        self._frame_task: asyncio.Task[None] | None = None
        self._frame_loop_active = False
        self._last_ready_url: str | None = None
        self._last_ready_at: float | None = None
        self._affordance_cache_url: str | None = None
        self._affordance_cache_ready_at: float | None = None
        self._affordance_cache_limit: int | None = None
        self._affordance_cache_value: (
            tuple[list[AffordanceSummary], list[OverlayStateSummary], list[ActiveOverlaySummary]] | None
        ) = None
        self._snapshot_registry = SnapshotRegistry()
        self._snapshot_cache_url: str | None = None
        self._snapshot_cache_ready_at: float | None = None
        self._snapshot_cache_limit: int | None = None
        self._snapshot_cache_value: PageSnapshot | None = None
        self._suppressed_overlay_targets: list[SuppressedOverlayTarget] = []
        self._ssrf_host_cache: dict[str, bool] = {}

    async def start(self) -> None:
        launch_args = [
            "--disable-gpu",
            "--mute-audio",
            "--autoplay-policy=user-gesture-required",
        ]
        if self._is_low_impact_media_site() and not self.safe_launch:
            launch_args.extend(
                [
                    "--disable-accelerated-2d-canvas",
                    "--disable-accelerated-video-decode",
                    "--disable-gpu-compositing",
                    "--disable-webgl",
                    "--use-angle=swiftshader",
                ]
            )
        self.playwright = await async_playwright().start()
        self._owns_browser = False
        self._owns_context = False
        self._owns_page = False

        if self.profile.mode == "attached":
            if self.profile.cdp_url is None:
                raise ValueError("Attached browser mode requires SENTINEL_BROWSER_CDP_URL.")
            self.browser = await self.playwright.chromium.connect_over_cdp(self.profile.cdp_url)
            self.context = self.browser.contexts[0] if self.browser.contexts else None
            if self.context is None:
                self.context = await self.browser.new_context(
                    viewport={"width": 1440, "height": 940},
                    reduced_motion="reduce",
                    service_workers="block",
                )
                self._owns_context = True
            self.page, self._owns_page = await self._select_attached_page()
        else:
            launch_options: dict[str, Any] = {
                "headless": True,
                "args": launch_args,
            }
            launch_channel = None if self.safe_launch else self.browser_channel
            if launch_channel is not None:
                launch_options["channel"] = launch_channel
            self.browser = await self.playwright.chromium.launch(**launch_options)
            self._owns_browser = True
            self.context = await self.browser.new_context(
                viewport={"width": 1440, "height": 940},
                reduced_motion="reduce",
                service_workers="block",
            )
            self._owns_context = True
            self.page = await self.context.new_page()
            self._owns_page = True

        if self.context is not None:
            await self.context.route("**/*", self._route_guarded_request)

    async def stop(self) -> None:
        await self._stop_frame_loop()
        if self.page is not None and not self.page.is_closed() and self._owns_page:
            await self.page.close()
        if self.context is not None and self._owns_context:
            await self.context.close()
        if self.browser is not None and self._owns_browser:
            await self.browser.close()
        if self.playwright is not None:
            await self.playwright.stop()
        self.page = None
        self.context = None
        self.browser = None
        self.playwright = None
        self._owns_browser = False
        self._owns_context = False
        self._owns_page = False
        self._last_ready_url = None
        self._last_ready_at = None
        self._suppressed_overlay_targets = []
        self._invalidate_observation_cache()

    async def focus_page(self) -> bool:
        self._ensure_page_available()
        try:
            await self.page.bring_to_front()
        except Exception:  # noqa: BLE001
            return False
        return True

    async def run(
        self,
        *,
        plan: list[BrowserPlanStep],
        goal: str,
        stop_condition: str,
        page_lock: asyncio.Lock,
        callbacks: BrowserRunCallbacks,
    ) -> int:
        if self.page is None:
            raise RuntimeError("Runner has not been started.")

        await self._start_frame_loop(page_lock=page_lock, callbacks=callbacks)
        completed_steps = 0
        try:
            for index, step in enumerate(plan, start=1):
                await callbacks.on_wait_for_resume()
                await callbacks.on_step_started(index, step)
                try:
                    async with page_lock:
                        await self._execute_step(step=step, callbacks=callbacks)
                        await callbacks.on_capture_frame()
                    await callbacks.on_step_completed(index, step)
                    completed_steps = index
                    evaluation = await self.evaluate_completion(
                        goal=goal,
                        stop_condition=stop_condition,
                        action=step.action,
                        target=step.target,
                    )
                    await callbacks.on_log(
                        "info",
                        (
                            f"Stop condition satisfied after step {index}."
                            if evaluation.matched
                            else f"Stop condition still pending after step {index}."
                        ),
                        {
                            "event": "stop_condition",
                            "status": evaluation.status,
                            "reason": evaluation.reason,
                        },
                    )
                    if evaluation.matched:
                        await callbacks.on_log(
                            "success",
                            f"Stop condition satisfied after step {index}. Ending the run.",
                            {
                                "event": "stop_condition",
                                "status": evaluation.status,
                                "reason": evaluation.reason,
                            },
                        )
                        return completed_steps
                    await callbacks.on_observe_window()
                except Exception as exc:  # noqa: BLE001
                    await callbacks.on_step_failed(index, step, exc)
                    raise
        finally:
            await self._stop_frame_loop()
        return completed_steps

    async def run_agent(
        self,
        *,
        goal: str,
        stop_condition: str,
        credentials_hint: str | None,
        agent: BrowserAgent,
        agent_config: BrowserAgentConfig,
        page_lock: asyncio.Lock,
        callbacks: BrowserRunCallbacks,
        start_from_current_page: bool = False,
    ) -> int:
        if self.page is None:
            raise RuntimeError("Runner has not been started.")

        history: list[str] = []
        completed_actions = 0
        low_impact_site = self._is_low_impact_media_site()
        try:
            async with page_lock:
                if start_from_current_page:
                    await callbacks.on_log("info", "Reusing the current page for the follow-up goal.", None)
                    await self._wait_for_page_ready()
                    await self._prepare_follow_up_page_state(
                        goal=goal,
                        stop_condition=stop_condition,
                        callbacks=callbacks,
                    )
                else:
                    await callbacks.on_log("info", f"Opening {self.site_url}.", None)
                    recovered = await self._navigate_with_recovery(
                        self.site_url,
                        action="opening the initial page",
                    )
                    if recovered:
                        await callbacks.on_log(
                            "warning",
                            "The browser page crashed during the initial load. Recreated the page and retried once.",
                            None,
                        )
                chokepoint = await self.detect_operator_chokepoint()
                if chokepoint is not None:
                    raise OperatorInterventionRequired(chokepoint)
                await callbacks.on_capture_frame()
                # On media-heavy pages, completion checks can be expensive before the first decision.
                # Skip that eager check so the agent can act quickly and spend budget on useful moves.
                if not low_impact_site:
                    initial_evaluation = await self.evaluate_completion(
                        goal=goal,
                        stop_condition=stop_condition,
                    )
                    if initial_evaluation.matched:
                        await callbacks.on_log(
                            "success",
                            "Current page already satisfies the stop condition. Ending the run.",
                            {
                                "event": "stop_condition",
                                "status": initial_evaluation.status,
                                "reason": initial_evaluation.reason,
                            },
                        )
                        history.append("finish: stop condition already satisfied on current page")
                        return completed_actions
            await self._start_frame_loop(page_lock=page_lock, callbacks=callbacks)
            recovered_failures = 0

            for index in range(1, agent_config.max_steps + 1):
                await callbacks.on_wait_for_resume()
                async with page_lock:
                    page_context = await self._prepare_page_context_for_agent(
                        goal=goal,
                        stop_condition=stop_condition,
                        callbacks=callbacks,
                    )
                raw_chokepoint = page_context.get("operator_chokepoint")
                if isinstance(raw_chokepoint, dict):
                    raise OperatorInterventionRequired(
                        OperatorChokepoint(
                            kind=str(raw_chokepoint.get("kind") or "checkpoint"),
                            summary=str(
                                raw_chokepoint.get("summary")
                                or "A browser checkpoint requires operator takeover."
                            ),
                            source=str(raw_chokepoint.get("source") or "page"),
                        )
                    )

                decision_started_at = perf_counter()
                try:
                    decision = await asyncio.to_thread(
                        agent.decide_next_action,
                        goal=goal,
                        stop_condition=stop_condition,
                        credentials_hint=credentials_hint,
                        page_context=page_context,
                        history=history,
                        config=agent_config,
                    )
                except Exception as exc:
                    await callbacks.on_log(
                        "error",
                        f"Decision {index} failed before execution: {exc}",
                        {
                            "event": "failure",
                            "category": "model_error",
                            "failure_message": str(exc),
                        },
                    )
                    raise
                decision_latency_ms = max(0, int((perf_counter() - decision_started_at) * 1000))
                await callbacks.on_log(
                    "info",
                    f"Decision {index} selected {decision.action}.",
                    {
                        "event": "model_decision",
                        "decision_index": index,
                        "latency_ms": decision_latency_ms,
                        "action": decision.action,
                        "target": decision.target,
                        "command": decision.command or None,
                        "ref": decision.ref or None,
                        "wait_kind": decision.wait_kind or None,
                    },
                )
                description = decision.reason or f"Agent action: {decision.action}"

                if decision.action == "finish":
                    await callbacks.on_log("success", description, None)
                    history.append(f"finish: {description}")
                    return completed_actions

                if decision.action == "fail":
                    error = ValueError(description or "The browser agent reported it is blocked.")
                    raise error

                step = BrowserPlanStep(
                    action=decision.action,
                    target=decision.target,
                    description=description,
                )
                await callbacks.on_step_started(index, step)

                try:
                    async with page_lock:
                        resolution = await self._execute_agent_action(decision=decision, callbacks=callbacks)
                        await callbacks.on_capture_frame()
                    recovered_failures = 0
                    completed_actions, finished = await self._complete_agent_step_after_resolution(
                        index=index,
                        decision=decision,
                        step=step,
                        resolution=resolution,
                        callbacks=callbacks,
                        goal=goal,
                        stop_condition=stop_condition,
                        history=history,
                    )
                    if finished:
                        return completed_actions
                except Exception as exc:  # noqa: BLE001
                    await callbacks.on_step_failed(index, step, exc)
                    history.append(
                        f"failed {decision.action} {decision.target or ''} {decision.text or ''}: {exc}".strip()
                    )
                    recovery_outcome = await callbacks.on_recovery(decision, exc)
                    if recovery_outcome.recovered:
                        recovered_failures = 0
                        history.append(
                            (
                                f"recovery {recovery_outcome.playbook} {recovery_outcome.strategy or 'none'} "
                                f"after {recovery_outcome.failure_mode}"
                            ).strip()
                        )
                        if recovery_outcome.strategy == "dismiss_overlay":
                            await callbacks.on_log(
                                "info",
                                "Overlay cleared. Retrying the interrupted browser action once before replanning.",
                                {
                                    "event": "recovery",
                                    "status": "retrying_original_action",
                                    "failure_mode": recovery_outcome.failure_mode,
                                    "playbook": recovery_outcome.playbook,
                                    "strategy": recovery_outcome.strategy,
                                    "action": decision.action,
                                    "target": decision.target,
                                },
                            )
                            try:
                                async with page_lock:
                                    resolution = await self._execute_agent_action(
                                        decision=decision,
                                        callbacks=callbacks,
                                    )
                                    await callbacks.on_capture_frame()
                                completed_actions, finished = await self._complete_agent_step_after_resolution(
                                    index=index,
                                    decision=decision,
                                    step=step,
                                    resolution=resolution,
                                    callbacks=callbacks,
                                    goal=goal,
                                    stop_condition=stop_condition,
                                    history=history,
                                )
                                if finished:
                                    return completed_actions
                                continue
                            except Exception as retry_exc:  # noqa: BLE001
                                history.append(
                                    (
                                        f"retry_failed {decision.action} {decision.target or ''} "
                                        f"{decision.text or ''}: {retry_exc}"
                                    ).strip()
                                )
                                await callbacks.on_log(
                                    "warning",
                                    (
                                        "The interrupted action still failed after overlay dismissal. "
                                        "Replanning without resurfacing the dismissed drawer controls."
                                    ),
                                    {
                                        "event": "recovery",
                                        "status": "retry_failed",
                                        "failure_mode": recovery_outcome.failure_mode,
                                        "playbook": recovery_outcome.playbook,
                                        "strategy": recovery_outcome.strategy,
                                        "action": decision.action,
                                        "target": decision.target,
                                        "reason": str(retry_exc),
                                    },
                                )
                        async with page_lock:
                            await callbacks.on_capture_frame()
                            evaluation = await self.evaluate_completion(
                                goal=goal,
                                stop_condition=stop_condition,
                                action=decision.action,
                                target=decision.target,
                            )
                        if evaluation.matched:
                            await callbacks.on_log(
                                "success",
                                "Stop condition satisfied during structured recovery. Ending the run.",
                                {
                                    "event": "stop_condition",
                                    "status": evaluation.status,
                                    "reason": evaluation.reason,
                                },
                            )
                            history.append(
                                (
                                    f"finish: stop condition satisfied during recovery via "
                                    f"{recovery_outcome.playbook} {recovery_outcome.strategy or ''}"
                                ).strip()
                            )
                            return completed_actions
                        await callbacks.on_log(
                            "info",
                            "Structured recovery updated the page state. Replanning the next browser action.",
                            {
                                "event": "recovery",
                                "status": "applied",
                                "failure_mode": recovery_outcome.failure_mode,
                                "playbook": recovery_outcome.playbook,
                                "strategy": recovery_outcome.strategy,
                            },
                        )
                        await callbacks.on_observe_window()
                        continue

                    recovered_failures += 1
                    await callbacks.on_log(
                        "warning",
                        (
                            "Agent action failed and structured recovery could not resolve it. "
                            "Retrying with a new plan."
                        ),
                        {
                            "event": "recovery",
                            "status": "escalated" if recovery_outcome.escalated else "failed",
                            "failure_mode": recovery_outcome.failure_mode,
                            "playbook": recovery_outcome.playbook,
                            "strategy": recovery_outcome.strategy,
                            "reason": recovery_outcome.reason,
                            "attempted_strategies": recovery_outcome.attempted_strategies,
                            "category": recovery_outcome.failure_category,
                        },
                    )
                    if recovered_failures >= 3:
                        raise ValueError(
                            "The browser agent hit three consecutive action failures and could not recover."
                        ) from exc

            if recovered_failures:
                raise ValueError(
                    "The browser agent hit its decision budget while trying to recover from failed actions."
                )
            raise ValueError("The browser agent hit its decision budget before finishing the mission.")
        finally:
            await self._stop_frame_loop()

    async def _complete_agent_step_after_resolution(
        self,
        *,
        index: int,
        decision: AgentDecision,
        step: BrowserPlanStep,
        resolution: ActionResolution,
        callbacks: BrowserRunCallbacks,
        goal: str,
        stop_condition: str,
        history: list[str],
    ) -> tuple[int, bool]:
        await callbacks.on_log(
            "info",
            f"Resolved {decision.action} target.",
            {
                "event": "selector_resolution",
                "action": resolution.action,
                "target": resolution.target,
                "intent": resolution.intent,
                "strategy": resolution.strategy,
                "selector": resolution.selector,
                "resolved_url": resolution.resolved_url,
                "snapshot_ref": resolution.snapshot_ref,
                "fallback_depth": resolution.fallback_depth,
                "attempted_selectors": resolution.attempted_selectors,
                "submitted": resolution.submitted,
                "selected_result": resolution.selected_result,
            },
        )
        history.append(
            f"{decision.action} {decision.target or ''} {decision.text or ''}".strip()
        )
        await callbacks.on_step_completed(index, step)
        evaluation = await self.evaluate_completion(
            goal=goal,
            stop_condition=stop_condition,
            action=decision.action,
            target=decision.target,
        )
        await callbacks.on_log(
            "info",
            (
                f"Stop condition satisfied after step {index}."
                if evaluation.matched
                else f"Stop condition still pending after step {index}."
            ),
            {
                "event": "stop_condition",
                "status": evaluation.status,
                "reason": evaluation.reason,
            },
        )
        if evaluation.matched:
            await callbacks.on_log(
                "success",
                f"Stop condition satisfied after step {index}. Ending the run.",
                {
                    "event": "stop_condition",
                    "status": evaluation.status,
                    "reason": evaluation.reason,
                },
            )
            history.append(
                f"finish: stop condition satisfied after {decision.action} {decision.target}".strip()
            )
            return index, True
        await callbacks.on_observe_window()
        return index, False

    async def _execute_step(
        self,
        *,
        step: BrowserPlanStep,
        callbacks: BrowserRunCallbacks,
    ) -> None:
        self._ensure_page_available()
        self._invalidate_observation_cache()

        action = step.action.lower()
        if action == "open":
            await callbacks.on_log("info", f"Opening {step.target or self.site_url}.", None)
            await self._open_target(step.target or self.site_url)
            return

        if action == "navigate":
            await callbacks.on_log("info", f"Navigating to {step.target or self.site_url}.", None)
            await self._open_target(step.target or self.site_url)
            return

        if action == "observe":
            await callbacks.on_log("info", "Observing the current page state.", None)
            await self._observe_page(step.target)
            return

        if action == "fill":
            await callbacks.on_log("info", "Filling the first matching form fields.", None)
            await self._fill_page(step.target)
            return

        if action == "click":
            await callbacks.on_log("info", f"Clicking target {step.target or 'first-link'}.", None)
            await self._click_target(step.target)
            return

        if action == "assert":
            await callbacks.on_log("info", "Checking the resulting page state.", None)
            await self._assert_page(step.target)
            return

        raise ValueError(f"Unsupported action: {step.action}")

    async def _execute_agent_action(
        self,
        *,
        decision: AgentDecision,
        callbacks: BrowserRunCallbacks,
    ) -> ActionResolution:
        self._invalidate_observation_cache()
        action = decision.action.lower()
        if action == "open":
            await callbacks.on_log("info", f"Agent opening {decision.target or self.site_url}.", None)
            return await self._open_target(decision.target or self.site_url)

        if action == "navigate":
            await callbacks.on_log("info", f"Agent navigating to {decision.target or self.site_url}.", None)
            return await self._open_target(decision.target or self.site_url)

        if action == "click":
            await callbacks.on_log("info", f"Agent clicking {decision.target}.", None)
            return await self._click_target(decision.target)

        if action == "click_ref":
            await callbacks.on_log("info", f"Agent clicking snapshot ref {decision.ref or decision.target}.", None)
            return await self._click_snapshot_ref(decision.ref or decision.target)

        if action == "type":
            await callbacks.on_log("info", f"Agent typing into {decision.target}.", None)
            return await self._type_target(decision.target, decision.text)

        if action == "type_ref":
            await callbacks.on_log("info", f"Agent typing into snapshot ref {decision.ref or decision.target}.", None)
            return await self._type_snapshot_ref(decision.ref or decision.target, decision.text)

        if action == "scroll":
            await callbacks.on_log("info", "Agent scrolling the page.", None)
            delta_y = int(decision.target) if decision.target.strip().lstrip("-").isdigit() else 900
            await self._scroll_page(delta_y)
            return ActionResolution(action="scroll", target=str(delta_y), strategy="mouse_wheel")

        if action == "wait":
            duration_ms = int(decision.target) if decision.target.strip().isdigit() else 1200
            await callbacks.on_log("info", f"Agent waiting {duration_ms}ms.", None)
            await self.page.wait_for_timeout(duration_ms)
            return ActionResolution(action="wait", target=str(duration_ms), strategy="fixed_delay")

        if action == "wait_for":
            await callbacks.on_log(
                "info",
                f"Agent waiting for {decision.wait_kind or 'condition'} {decision.ref or decision.target}.",
                None,
            )
            return await self._wait_for_condition(
                wait_kind=decision.wait_kind or "timeout",
                target=decision.target,
                ref=decision.ref,
                timeout_ms=decision.timeout_ms,
            )

        raise ValueError(f"Unsupported agent action: {decision.action}")

    async def _execute_intent_action(
        self,
        *,
        action: str,
        target: str,
        text: str = "",
    ) -> ActionResolution:
        executor = IntentExecutorFactory.create(
            self,
            action=action,
            target=target,
            text=text,
        )
        return self._action_resolution_from_intent(await executor.execute())

    def _action_resolution_from_intent(self, result: IntentExecutionResult) -> ActionResolution:
        return ActionResolution(
            action=result.action,
            target=result.target,
            intent=result.intent,
            strategy=result.strategy,
            selector=result.selector,
            resolved_url=result.resolved_url,
            snapshot_ref=None,
            fallback_depth=result.fallback_depth,
            attempted_selectors=result.attempted_selectors,
            submitted=result.submitted,
            selected_result=result.selected_result,
        )

    def _resolve_url(self, target: str) -> str:
        candidate = target.strip() or self.site_url
        if candidate.startswith(("http://", "https://")):
            return candidate
        return urljoin(self.site_url.rstrip("/") + "/", candidate.lstrip("/"))

    async def evaluate_completion(
        self,
        *,
        goal: str,
        stop_condition: str,
        action: str = "",
        target: str = "",
    ) -> StopConditionEvaluation:
        self._ensure_page_available()

        condition_text = f"{goal} {stop_condition}".strip().lower()
        if not condition_text:
            return StopConditionEvaluation(matched=False, status="not_matched", reason="no_condition")

        current_url = self.page.url.rstrip("/")
        if not current_url:
            return StopConditionEvaluation(matched=False, status="not_matched", reason="no_current_url")

        explicit_urls = re.findall(r"https?://[^\s)]+", f"{goal}\n{stop_condition}")
        for candidate in explicit_urls:
            if current_url.startswith(candidate.rstrip("/")):
                return StopConditionEvaluation(matched=True, status="matched", reason="explicit_url_match")

        decision_target = target.strip()
        if action in {"open", "navigate", "click"} and decision_target.startswith(("http://", "https://", "/")):
            target_url = self._resolve_url(decision_target).rstrip("/")
            if current_url.startswith(target_url) and any(
                token in condition_text for token in {"link", "open", "opened", "url", "page"}
            ):
                return StopConditionEvaluation(matched=True, status="matched", reason="decision_target_match")

        if any(
            phrase in condition_text
            for phrase in {
                "link is open",
                "link opened",
                "opened the link",
                "page is open",
                "url is open",
            }
        ):
            site_parts = urlparse(self.site_url)
            current_parts = urlparse(current_url)
            if current_parts.netloc and current_parts.netloc != site_parts.netloc:
                return StopConditionEvaluation(matched=True, status="matched", reason="external_navigation_match")

        try:
            completion_context = await self._collect_completion_context()
        except Exception:  # noqa: BLE001
            return StopConditionEvaluation(matched=False, status="not_matched", reason="completion_context_unavailable")
        page_state_reason = self._page_state_completion_reason(
            goal=goal,
            stop_condition=stop_condition,
            completion_context=completion_context,
        )
        if page_state_reason is not None:
            return StopConditionEvaluation(matched=True, status="matched", reason=page_state_reason)

        return StopConditionEvaluation(matched=False, status="not_matched", reason="condition_not_met")

    async def _collect_completion_context(self) -> dict[str, Any]:
        self._ensure_page_available()
        body_text = await self._body_text(max_chars=2200)
        return {
            "url": self.page.url,
            "title": await self.page.title(),
            "headings": await self._collect_visible_texts("h1, h2, h3", limit=6),
            "body_preview": body_text[:1400],
        }

    def _page_state_completion_reason(
        self,
        *,
        goal: str,
        stop_condition: str,
        completion_context: dict[str, Any],
    ) -> str | None:
        texts = [
            str(completion_context.get("title", "")),
            " ".join(str(item) for item in completion_context.get("headings", []) or []),
            str(completion_context.get("body_preview", "")),
        ]
        corpus = " ".join(texts).lower()
        if not corpus.strip():
            return None

        candidates = _completion_candidate_phrases(stop_condition) or _completion_candidate_phrases(goal)
        for phrase in candidates:
            lowered_phrase = phrase.lower()
            if lowered_phrase and lowered_phrase in corpus:
                return "page_state_phrase_match"
            tokens = [
                token
                for token in re.findall(r"[a-z0-9]+", lowered_phrase)
                if len(token) > 2 and token not in COMPLETION_STOP_WORDS
            ]
            if len(tokens) < 1:
                continue
            if all(token in corpus for token in tokens):
                return "page_state_token_match"
        return None

    async def _observe_page(self, target: str) -> None:
        self._ensure_page_available()

        trimmed_target = target.strip()
        if trimmed_target:
            target_url = self._resolve_url(trimmed_target)
            current_url = self.page.url.rstrip("/")
            if current_url != target_url.rstrip("/"):
                await self.page.goto(target_url, wait_until="domcontentloaded")
                await self._wait_for_page_ready()
                return

        await self._wait_for_page_ready()

    async def _fill_page(self, target: str) -> None:
        self._ensure_page_available()

        parsed_target = self._resolve_url(target) if target.strip() else self.page.url
        if urlparse(parsed_target).scheme:
            await self.page.goto(parsed_target, wait_until="domcontentloaded")
            await self._wait_for_page_ready()

        field_filled = False
        field_configs = [
            ("input[type='email'], input[name*='email' i]", "demo@example.com"),
            ("input[type='password'], input[name*='password' i]", "Password123!"),
            ("input[name*='name' i], input[autocomplete='name']", "Sentinel QA"),
            ("input[type='text'], textarea", "Sentinel QA generated value"),
        ]
        for selector, value in field_configs:
            locator = self.page.locator(selector)
            if await self._fill_first_editable(locator, value):
                field_filled = True

        if not field_filled:
            raise ValueError("No visible, editable fields were found on the current page.")

    async def _type_target(self, target: str, text_value: str) -> ActionResolution:
        return await self._execute_intent_action(action="type", target=target, text=text_value)

    async def _click_target(self, target: str) -> ActionResolution:
        return await self._execute_intent_action(action="click", target=target)

    async def _open_target(self, target: str) -> ActionResolution:
        return await self._execute_intent_action(action="open", target=target)

    async def _click_snapshot_ref(self, ref: str) -> ActionResolution:
        snapshot_target = await self._resolve_snapshot_target(ref)
        outcome = await self._click_locator_with_handoff(
            self.page.locator(snapshot_target.selector),
            target=snapshot_target.label or ref,
            selector=snapshot_target.selector,
            strategy="snapshot_ref",
        )
        return ActionResolution(
            action="click_ref",
            target=str(snapshot_target.ref),
            intent="click",
            strategy=getattr(outcome, "strategy", "snapshot_ref"),
            selector=getattr(outcome, "selector", snapshot_target.selector),
            resolved_url=getattr(outcome, "resolved_url", self.page.url),
            snapshot_ref=str(snapshot_target.ref),
        )

    async def _type_snapshot_ref(self, ref: str, text_value: str) -> ActionResolution:
        if not text_value.strip():
            raise ValueError("Type text is empty.")
        snapshot_target = await self._resolve_snapshot_target(ref)
        if not await self._fill_first_editable(self.page.locator(snapshot_target.selector), text_value):
            raise ValueError(f"Could not type into snapshot ref {snapshot_target.ref}.")
        return ActionResolution(
            action="type_ref",
            target=str(snapshot_target.ref),
            intent="type",
            strategy="snapshot_ref",
            selector=snapshot_target.selector,
            resolved_url=self.page.url,
            snapshot_ref=str(snapshot_target.ref),
        )

    async def _wait_for_condition(
        self,
        *,
        wait_kind: str,
        target: str,
        ref: str = "",
        timeout_ms: int | None = None,
    ) -> ActionResolution:
        self._ensure_page_available()

        effective_timeout = (
            timeout_ms if timeout_ms is not None else max(0, self._settings.browser_wait_timeout_ms)
        )
        normalized_kind = wait_kind.strip().lower() or "timeout"

        if normalized_kind == "timeout":
            duration_ms = int(target) if target.strip().isdigit() else effective_timeout
            await self.page.wait_for_timeout(duration_ms)
            return ActionResolution(
                action="wait_for",
                target=str(duration_ms),
                strategy="timeout",
                resolved_url=self.page.url,
            )

        if normalized_kind == "load":
            state = target.strip().lower() or "load"
            await self.page.wait_for_load_state(state, timeout=effective_timeout)
            self._last_ready_url = self.page.url.rstrip("/")
            self._last_ready_at = perf_counter()
            return ActionResolution(
                action="wait_for",
                target=state,
                strategy="load_state",
                resolved_url=self.page.url,
            )

        if normalized_kind == "url":
            await self.page.wait_for_url(target, timeout=effective_timeout)
            self._last_ready_url = self.page.url.rstrip("/")
            self._last_ready_at = perf_counter()
            self._invalidate_observation_cache()
            return ActionResolution(
                action="wait_for",
                target=target,
                strategy="url_match",
                resolved_url=self.page.url,
            )

        if normalized_kind == "js":
            await self.page.wait_for_function(target, timeout=effective_timeout)
            return ActionResolution(
                action="wait_for",
                target=target,
                strategy="js_predicate",
                resolved_url=self.page.url,
            )

        if normalized_kind in {"visible", "interactive", "enabled"}:
            snapshot_target = await self._resolve_snapshot_target(ref or target)
            locator = self.page.locator(snapshot_target.selector).first
            await locator.wait_for(state="visible", timeout=effective_timeout)
            if normalized_kind in {"interactive", "enabled"}:
                await self.page.wait_for_function(
                    """
                    ({ selector }) => {
                        const element = document.querySelector(selector);
                        if (!element) {
                            return false;
                        }
                        if (element.getAttribute("aria-disabled") === "true") {
                            return false;
                        }
                        if ("disabled" in element && element.disabled) {
                            return false;
                        }
                        const style = window.getComputedStyle(element);
                        return style.pointerEvents !== "none";
                    }
                    """,
                    arg={"selector": snapshot_target.selector},
                    timeout=effective_timeout,
                )
            return ActionResolution(
                action="wait_for",
                target=str(snapshot_target.ref),
                strategy=f"{normalized_kind}_snapshot_ref",
                selector=snapshot_target.selector,
                resolved_url=self.page.url,
                snapshot_ref=str(snapshot_target.ref),
            )

        raise ValueError(f"Unsupported wait predicate: {wait_kind}")

    async def _assert_page(self, target: str) -> None:
        self._ensure_page_available()

        body_text = (await self._body_text()).strip()
        if not body_text:
            raise ValueError("The page body is empty.")

        trimmed = target.strip()
        if not trimmed:
            return

        resolved_target = self._resolve_url(trimmed)
        current = urlparse(self.page.url)
        expected = urlparse(resolved_target)

        if current.netloc != expected.netloc:
            raise ValueError(f"Expected hostname {expected.netloc}, got {current.netloc}.")

        expected_path = expected.path.rstrip("/")
        current_path = current.path.rstrip("/")
        if expected_path and expected_path != current_path and not current_path.startswith(expected_path):
            raise ValueError(f"Expected path starting with {expected.path}, got {current.path}.")

        if trimmed.startswith(("http://", "https://", "/")):
            return

        if trimmed.lower() not in body_text.lower():
            raise ValueError(f"Expected page content to mention {trimmed!r}.")

    async def _open_first_internal_link(self) -> ActionResolution:
        self._ensure_page_available()

        links = self.page.locator("a[href]")
        count = await links.count()
        for index in range(count):
            candidate = links.nth(index)
            href = await candidate.get_attribute("href")
            if not href:
                continue
            if href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue

            if href.startswith(("http://", "https://")):
                target = urlparse(href)
                current = urlparse(self.site_url)
                if target.netloc != current.netloc:
                    continue
                await self._navigate_with_recovery(href, action=f"opening {href}")
                return ActionResolution(
                    action="click",
                    target="first-link",
                    strategy="first_internal_link",
                    resolved_url=href,
                )

            resolved_url = self._resolve_url(href)
            await self._navigate_with_recovery(resolved_url, action=f"opening {resolved_url}")
            return ActionResolution(
                action="click",
                target="first-link",
                strategy="first_internal_link",
                resolved_url=resolved_url,
            )

        raise ValueError("No internal links were available for the click step.")

    async def _fill_first_editable(self, locator, value: str) -> bool:
        count = min(await locator.count(), 6)
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                if await candidate.is_disabled():
                    continue
                is_readonly = await candidate.evaluate("el => Boolean(el.readOnly)")
                if is_readonly:
                    continue
                await candidate.fill(value, timeout=2_500)
                return True
            except Exception:  # noqa: BLE001
                continue

        return False

    async def _click_locator_with_handoff(
        self,
        locator,
        *,
        target: str,
        selector: str,
        strategy: str,
    ) -> ActionResolution:
        self._ensure_page_available()

        candidate = locator.first
        popup_task: asyncio.Task[Page] | None = None
        if self.context is not None:
            popup_task = asyncio.create_task(self.context.wait_for_event("page", timeout=5_000))

        try:
            await candidate.click()
        except Exception:
            if popup_task is not None:
                popup_task.cancel()
                try:
                    await popup_task
                except (asyncio.CancelledError, Exception):  # noqa: PERF203
                    pass
            raise

        popup_page: Page | None = None
        if popup_task is not None:
            try:
                popup_page = await asyncio.wait_for(asyncio.shield(popup_task), timeout=0.75)
            except asyncio.TimeoutError:
                popup_task.cancel()
                try:
                    await popup_task
                except (asyncio.CancelledError, Exception):  # noqa: PERF203
                    pass
            except PlaywrightTimeoutError:
                popup_page = None
            except Exception:  # noqa: BLE001
                popup_page = None

        if popup_page is not None and not popup_page.is_closed():
            await self._activate_page(popup_page)
            return ActionResolution(
                action="click",
                target=target,
                selector=selector,
                strategy=f"{strategy}_popup",
                resolved_url=self.page.url,
            )

        await self._wait_for_page_ready()
        return ActionResolution(
            action="click",
            target=target,
            selector=selector,
            strategy=strategy,
            resolved_url=self.page.url,
        )

    async def _activate_page(self, page: Page) -> None:
        self.page = page
        self._invalidate_observation_cache()
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        await self._wait_for_page_ready()

    async def capture_snapshot(self, *, limit: int | None = None) -> PageSnapshot:
        self._ensure_page_available()
        await self._wait_for_page_ready()
        effective_limit = limit if limit is not None else self._settings.browser_snapshot_limit
        current_url = self.page.url.rstrip("/")
        if (
            self._snapshot_cache_value is not None
            and self._snapshot_cache_url == current_url
            and self._snapshot_cache_limit == effective_limit
            and self._snapshot_cache_ready_at == self._last_ready_at
        ):
            return self._snapshot_cache_value

        affordances, _, active_overlays = await self._describe_affordances(limit=effective_limit)
        snapshot = self._build_snapshot(
            title=await self.page.title(),
            affordances=affordances,
            active_overlays=active_overlays,
            limit=effective_limit,
        )
        self._store_snapshot_cache(url=current_url, limit=effective_limit, value=snapshot)
        return snapshot

    async def detect_operator_chokepoint(self) -> OperatorChokepoint | None:
        self._ensure_page_available()
        await self._wait_for_page_ready()
        return self._detect_operator_chokepoint_from_signals(
            url=self.page.url,
            title=await self.page.title(),
            body_text=await self._body_text(max_chars=2600),
        )

    def _detect_operator_chokepoint_from_signals(
        self,
        *,
        url: str,
        title: str,
        body_text: str,
    ) -> OperatorChokepoint | None:
        normalized_url = (url or "").strip().lower()
        normalized_title = " ".join((title or "").split()).strip().lower()
        normalized_body = " ".join((body_text or "").split()).strip().lower()
        corpus = " ".join(part for part in [normalized_url, normalized_title, normalized_body] if part)
        if not corpus:
            return None

        patterns: list[tuple[str, tuple[str, ...], str]] = [
            (
                "datadome",
                (
                    "datadome",
                    "access is temporarily restricted",
                    "automated (bot) activity",
                    "we detected unusual activity",
                ),
                "Blocked by an anti-bot challenge page. Handing off to the operator.",
            ),
            (
                "captcha",
                (
                    "captcha",
                    "verify you are human",
                    "security check",
                    "complete the challenge",
                    "hcaptcha",
                    "recaptcha",
                ),
                "A CAPTCHA or human-verification checkpoint is visible. Handing off to the operator.",
            ),
            (
                "checkpoint",
                (
                    "checking your browser",
                    "please enable cookies",
                    "unusual traffic",
                    "press and hold",
                    "one more step",
                ),
                "A browser checkpoint is blocking progress. Handing off to the operator.",
            ),
        ]
        for kind, needles, summary in patterns:
            if any(needle in corpus for needle in needles):
                source = "url" if any(needle in normalized_url for needle in needles) else "body"
                return OperatorChokepoint(kind=kind, summary=summary, source=source)
        return None

    def _build_snapshot(
        self,
        *,
        title: str,
        affordances: list[AffordanceSummary],
        active_overlays: list[ActiveOverlaySummary],
        limit: int,
    ) -> PageSnapshot:
        return self._snapshot_registry.build(
            url=self.page.url,
            title=title,
            affordances=affordances,
            active_overlays=active_overlays,
            viewport=self._viewport_size(),
            limit=limit,
            overlay_limit=self._settings.browser_snapshot_overlay_limit,
        )

    async def _resolve_snapshot_target(self, ref: int | str) -> SnapshotTarget:
        snapshot = await self.capture_snapshot()
        target = snapshot.resolve(ref)
        if target is not None:
            if self._matches_suppressed_overlay_target(
                selector=target.selector,
                label=target.label,
                description=target.description,
                signals=target.signals,
                category=target.category,
                role=target.role or "",
            ):
                raise ValueError(
                    f"Snapshot ref {ref!r} is temporarily suppressed after dismissing an obstructing overlay."
                )
            return target

        self._invalidate_observation_cache()
        refreshed_snapshot = await self.capture_snapshot()
        target = refreshed_snapshot.resolve(ref)
        if target is None:
            raise ValueError(f"Snapshot ref {ref!r} is not available on the current page.")
        if self._matches_suppressed_overlay_target(
            selector=target.selector,
            label=target.label,
            description=target.description,
            signals=target.signals,
            category=target.category,
            role=target.role or "",
        ):
            raise ValueError(
                f"Snapshot ref {ref!r} is temporarily suppressed after dismissing an obstructing overlay."
            )
        return target

    async def _prepare_page_context_for_agent(
        self,
        *,
        goal: str,
        stop_condition: str,
        callbacks: BrowserRunCallbacks,
    ) -> dict[str, Any]:
        page_context = await self.describe_current_page()
        combined_goal = " ".join(part for part in [goal, stop_condition] if part).strip()
        if self._should_auto_dismiss_nuisance_overlay(page_context, combined_goal):
            dismissed = await self._dismiss_active_overlays(wait_ms=180)
            if dismissed:
                await callbacks.on_log(
                    "info",
                    "Dismissed an obstructing messages-style overlay before the next browser decision.",
                    {
                        "event": "overlay",
                        "action": "dismiss",
                        "source": "agent_preflight",
                    },
                )
                page_context = await self.describe_current_page()
            else:
                await callbacks.on_log(
                    "warning",
                    "A messages-style overlay remained after bounded dismiss attempts.",
                    {
                        "event": "overlay",
                        "action": "dismiss_failed",
                        "source": "agent_preflight",
                    },
                )
        return self._filter_page_context_for_agent(page_context)

    async def _describe_page_context_for_agent(self) -> dict[str, Any]:
        page_context = await self.describe_current_page()
        return self._filter_page_context_for_agent(page_context)

    def _filter_page_context_for_agent(self, page_context: dict[str, Any]) -> dict[str, Any]:
        if not self._suppressed_overlay_targets:
            return page_context
        filtered_context = self._apply_overlay_prompt_suppression(page_context)
        self._consume_overlay_prompt_suppression()
        return filtered_context

    def _apply_overlay_prompt_suppression(self, page_context: dict[str, Any]) -> dict[str, Any]:
        filtered_context = dict(page_context)
        filtered_context["affordances"] = [
            item
            for item in page_context.get("affordances", []) or []
            if not self._matches_suppressed_overlay_target(
                selector=str(item.get("selector") or ""),
                label=str(item.get("label") or ""),
                description=str(item.get("description") or ""),
                signals=[str(signal) for signal in item.get("signals", []) or []],
                category="candidate",
                role=str(item.get("role") or ""),
            )
        ]
        filtered_context["active_overlays"] = [
            item
            for item in page_context.get("active_overlays", []) or []
            if not self._matches_suppressed_overlay_target(
                selector=str(item.get("selector") or ""),
                label=str(item.get("label") or ""),
                description="",
                signals=[],
                category="overlay",
                role=str(item.get("role") or ""),
            )
        ]

        snapshot = page_context.get("snapshot")
        if isinstance(snapshot, dict):
            filtered_snapshot = dict(snapshot)
            snapshot_targets = [
                item
                for item in snapshot.get("targets", []) or []
                if isinstance(item, dict)
            ]
            snapshot_lines = list(snapshot.get("lines", []) or [])
            kept_targets: list[dict[str, Any]] = []
            kept_lines: list[str] = []
            for index, item in enumerate(snapshot_targets):
                if self._matches_suppressed_overlay_target(
                    selector=str(item.get("selector") or ""),
                    label=str(item.get("label") or ""),
                    description=str(item.get("description") or ""),
                    signals=[str(signal) for signal in item.get("signals", []) or []],
                    category=str(item.get("category") or ""),
                    role=str(item.get("role") or ""),
                ):
                    continue
                kept_targets.append(item)
                if index < len(snapshot_lines):
                    kept_lines.append(str(snapshot_lines[index]))
            filtered_snapshot["targets"] = kept_targets
            filtered_snapshot["lines"] = kept_lines
            filtered_snapshot["count"] = len(kept_targets)
            filtered_context["snapshot"] = filtered_snapshot
            filtered_context["snapshot_lines"] = kept_lines

        return filtered_context

    def _remember_dismissed_overlay_targets(
        self,
        *,
        page_context: dict[str, Any],
        dismiss_target: str = "",
        decision_budget: int = 2,
    ) -> None:
        candidates: list[SuppressedOverlayTarget] = []
        dismiss_entry = self._suppressed_overlay_entry_from_target(
            page_context=page_context,
            target=dismiss_target,
            decision_budget=decision_budget,
        )
        if dismiss_entry is not None:
            candidates.append(dismiss_entry)

        for item in page_context.get("active_overlays", []) or []:
            entry = self._build_suppressed_overlay_target(
                selector=str(item.get("selector") or ""),
                label=str(item.get("label") or ""),
                description=str(item.get("role") or ""),
                decision_budget=decision_budget,
            )
            if entry is not None:
                candidates.append(entry)

        for item in candidates:
            self._register_suppressed_overlay_target(item)

    def _suppressed_overlay_entry_from_target(
        self,
        *,
        page_context: dict[str, Any],
        target: str,
        decision_budget: int,
    ) -> SuppressedOverlayTarget | None:
        normalized_target = target.strip()
        if not normalized_target:
            return None

        normalized_selector = self._normalized_overlay_selector(normalized_target)
        normalized_label = self._normalize_click_label(normalized_target)
        for item in page_context.get("affordances", []) or []:
            selector = str(item.get("selector") or "")
            label = str(item.get("label") or "")
            if (
                normalized_selector
                and normalized_selector == self._normalized_overlay_selector(selector)
            ) or (normalized_label and normalized_label == self._normalize_click_label(label)):
                return self._build_suppressed_overlay_target(
                    selector=selector,
                    label=label,
                    description=str(item.get("description") or ""),
                    decision_budget=decision_budget,
                )

        return self._build_suppressed_overlay_target(
            selector=normalized_target if self._is_explicit_locator(normalized_target) else "",
            label="" if self._is_explicit_locator(normalized_target) else normalized_target,
            description="",
            decision_budget=decision_budget,
        )

    def _build_suppressed_overlay_target(
        self,
        *,
        selector: str,
        label: str,
        description: str,
        decision_budget: int,
    ) -> SuppressedOverlayTarget | None:
        normalized_selector = self._normalized_overlay_selector(selector)
        normalized_label = self._normalize_click_label(label)
        terms = tuple(
            sorted(
                {
                    *self._overlay_suppression_terms(label),
                    *self._overlay_suppression_terms(description),
                    *self._overlay_suppression_terms(selector),
                }
            )
        )
        if not normalized_selector and not normalized_label and not terms:
            return None
        return SuppressedOverlayTarget(
            selector=normalized_selector,
            label=normalized_label,
            terms=terms,
            remaining_decisions=max(1, decision_budget),
        )

    def _register_suppressed_overlay_target(self, entry: SuppressedOverlayTarget) -> None:
        for existing in self._suppressed_overlay_targets:
            if (
                existing.selector == entry.selector
                and existing.label == entry.label
                and existing.terms == entry.terms
            ):
                existing.remaining_decisions = max(existing.remaining_decisions, entry.remaining_decisions)
                return
        self._suppressed_overlay_targets.append(entry)

    def _consume_overlay_prompt_suppression(self) -> None:
        remaining: list[SuppressedOverlayTarget] = []
        for item in self._suppressed_overlay_targets:
            next_budget = item.remaining_decisions - 1
            if next_budget <= 0:
                continue
            remaining.append(
                SuppressedOverlayTarget(
                    selector=item.selector,
                    label=item.label,
                    terms=item.terms,
                    remaining_decisions=next_budget,
                )
            )
        self._suppressed_overlay_targets = remaining

    def _matches_suppressed_overlay_target(
        self,
        *,
        selector: str,
        label: str,
        description: str,
        signals: list[str],
        category: str,
        role: str,
    ) -> bool:
        if not self._suppressed_overlay_targets:
            return False

        normalized_selector = self._normalized_overlay_selector(selector)
        normalized_label = self._normalize_click_label(label)
        candidate_terms = {
            *self._overlay_suppression_terms(label),
            *self._overlay_suppression_terms(description),
            *self._overlay_suppression_terms(selector),
            *self._overlay_suppression_terms(role),
        }
        signal_set = {str(signal) for signal in signals}

        for item in self._suppressed_overlay_targets:
            if item.selector and normalized_selector and item.selector == normalized_selector:
                return True
            if item.label and normalized_label and item.label == normalized_label:
                return True
            if item.terms and candidate_terms & set(item.terms):
                if category == "overlay" or "overlay_child" in signal_set or item.label == normalized_label:
                    return True
        return False

    def _normalized_overlay_selector(self, value: str) -> str:
        return " ".join(value.split()).strip().lower()

    def _overlay_suppression_terms(self, value: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-z0-9]+", value.lower())
            if len(token) > 3 and token not in OVERLAY_SUPPRESSION_STOP_TOKENS
        }

    def _viewport_size(self) -> dict[str, int]:
        if self.page is None:
            return {"width": 1440, "height": 940}
        viewport = getattr(self.page, "viewport_size", None)
        if isinstance(viewport, dict):
            width = int(viewport.get("width") or 1440)
            height = int(viewport.get("height") or 940)
            return {"width": width, "height": height}
        return {"width": 1440, "height": 940}

    async def describe_current_page(self) -> dict[str, Any]:
        self._ensure_page_available()
        await self._wait_for_page_ready()
        if self._is_low_impact_media_site(self.page.url):
            return await self._describe_current_page_low_impact()

        body_text = await self._body_text(max_chars=2600)
        page_title = await self.page.title()
        chokepoint = self._detect_operator_chokepoint_from_signals(
            url=self.page.url,
            title=page_title,
            body_text=body_text,
        )
        affordances, overlay_states, active_overlays = await self._describe_affordances(limit=12)
        snapshot = self._build_snapshot(
            title=page_title,
            affordances=affordances,
            active_overlays=active_overlays,
            limit=self._settings.browser_snapshot_limit,
        )
        self._store_snapshot_cache(url=self.page.url.rstrip("/"), limit=self._settings.browser_snapshot_limit, value=snapshot)
        return {
            "url": self.page.url,
            "title": page_title,
            "headings": await self._collect_visible_texts("h1, h2, h3", limit=6),
            "buttons": await self._collect_visible_labels(
                "button, input[type='submit'], [role='button'], [role='tab'], tp-yt-paper-button",
                limit=30,
            ),
            "tabs": await self._collect_visible_labels("[role='tab']", limit=12),
            "links": await self._collect_visible_links(limit=10),
            "inputs": await self._collect_visible_inputs(limit=10),
            "affordances": [asdict(item) for item in affordances],
            "overlay_states": [asdict(item) for item in overlay_states],
            "active_overlays": [asdict(item) for item in active_overlays],
            "snapshot": snapshot.to_context(),
            "snapshot_lines": snapshot.lines(),
            "operator_chokepoint": asdict(chokepoint) if chokepoint is not None else None,
            "body_preview": body_text[:1400],
        }

    async def _describe_current_page_low_impact(self) -> dict[str, Any]:
        self._ensure_page_available()
        body_text = await self._body_text(max_chars=1400)
        affordances, _, active_overlays = await self._describe_affordances(limit=8)
        page_title = await self.page.title()
        chokepoint = self._detect_operator_chokepoint_from_signals(
            url=self.page.url,
            title=page_title,
            body_text=body_text,
        )
        snapshot = self._build_snapshot(
            title=page_title,
            affordances=affordances,
            active_overlays=active_overlays,
            limit=min(8, self._settings.browser_snapshot_limit),
        )
        self._store_snapshot_cache(
            url=self.page.url.rstrip("/"),
            limit=min(8, self._settings.browser_snapshot_limit),
            value=snapshot,
        )
        quick_buttons = await self._collect_visible_labels(
            "button, [role='button'], tp-yt-paper-button, a[href]",
            limit=12,
        )
        quick_links = await self._collect_visible_links(limit=6)
        return {
            "url": self.page.url,
            "title": page_title,
            "headings": await self._collect_visible_texts("h1, h2", limit=3),
            "buttons": quick_buttons,
            "links": quick_links,
            "inputs": [],
            "affordances": [asdict(item) for item in affordances],
            "overlay_states": [],
            "active_overlays": [asdict(item) for item in active_overlays],
            "snapshot": snapshot.to_context(),
            "snapshot_lines": snapshot.lines(),
            "operator_chokepoint": asdict(chokepoint) if chokepoint is not None else None,
            "body_preview": body_text[:900],
        }

    async def _describe_affordances(
        self,
        *,
        limit: int,
    ) -> tuple[list[AffordanceSummary], list[OverlayStateSummary], list[ActiveOverlaySummary]]:
        current_url = self.page.url.rstrip("/")
        if (
            self._affordance_cache_value is not None
            and self._affordance_cache_url == current_url
            and self._affordance_cache_limit == limit
            and self._affordance_cache_ready_at == self._last_ready_at
        ):
            return self._affordance_cache_value

        baseline_payload = await self._scan_affordance_payload()
        active_overlays = summarize_active_overlays(baseline_payload.get("overlays"))
        baseline_affordances = summarize_affordances(
            baseline_payload.get("candidates"),
            limit=limit,
        )
        if self._is_low_impact_media_site(self.page.url):
            result = (baseline_affordances, [], active_overlays)
            self._store_affordance_cache(url=current_url, limit=limit, value=result)
            return result
        if any(
            affordance.type == "input" and "search_keyword" in affordance.signals
            for affordance in baseline_affordances
        ):
            result = (baseline_affordances, [], active_overlays)
            self._store_affordance_cache(url=current_url, limit=limit, value=result)
            return result

        dynamic_affordances, overlay_states = await self._probe_dynamic_affordances(
            baseline_payload=baseline_payload,
            affordances=baseline_affordances,
            limit=limit,
        )
        result = (
            merge_affordances(
                baseline_affordances,
                dynamic_affordances,
                limit=limit,
            ),
            overlay_states,
            active_overlays,
        )
        self._store_affordance_cache(url=current_url, limit=limit, value=result)
        return result

    async def _prepare_follow_up_page_state(
        self,
        *,
        goal: str,
        stop_condition: str,
        callbacks: BrowserRunCallbacks,
    ) -> None:
        overlays = await self._current_active_overlays()
        if not overlays:
            return
        combined_goal = " ".join(part for part in [goal, stop_condition] if part).strip()
        if not self._should_auto_dismiss_active_overlays(combined_goal, overlays):
            return
        dismissed = await self._dismiss_active_overlays(wait_ms=180)
        if dismissed:
            await callbacks.on_log(
                "info",
                "Dismissed an open overlay before continuing the follow-up goal.",
                {
                    "event": "overlay",
                    "action": "dismiss",
                    "source": "follow_up_preflight",
                    "count": len(overlays),
                },
            )
            return
        await callbacks.on_log(
            "warning",
            "An open overlay remained after bounded dismiss attempts.",
            {
                "event": "overlay",
                "action": "dismiss_failed",
                "source": "follow_up_preflight",
                "count": len(overlays),
            },
        )

    async def _current_active_overlays(self) -> list[ActiveOverlaySummary]:
        payload = await self._scan_affordance_payload()
        return summarize_active_overlays(payload.get("overlays"))

    def _should_auto_dismiss_active_overlays(
        self,
        goal_text: str,
        active_overlays: list[ActiveOverlaySummary],
    ) -> bool:
        normalized_goal = self._normalize_click_label(goal_text)
        if not active_overlays:
            return False
        if not normalized_goal:
            return True
        if any(token in normalized_goal for token in {"dialog", "modal", "overlay", "popup"}):
            return False
        overlay_tokens = {
            token
            for overlay in active_overlays
            for token in re.findall(r"[a-z0-9]+", f"{overlay.label} {overlay.role}".lower())
            if len(token) > 3
        }
        if any(token in normalized_goal for token in overlay_tokens):
            return False
        return True

    def _should_auto_dismiss_nuisance_overlay(
        self,
        page_context: dict[str, Any],
        goal_text: str,
    ) -> bool:
        if not overlay_obstruction_present(page_context):
            return False
        nuisance_tokens = self._nuisance_overlay_tokens(page_context)
        if not nuisance_tokens:
            return False
        normalized_goal = self._normalize_click_label(goal_text)
        return not any(token in normalized_goal for token in nuisance_tokens)

    def _nuisance_overlay_tokens(self, page_context: dict[str, Any]) -> set[str]:
        values: list[str] = []
        for item in page_context.get("active_overlays", []) or []:
            if not isinstance(item, dict):
                continue
            values.extend(
                [
                    str(item.get("label") or ""),
                    str(item.get("role") or ""),
                    str(item.get("selector") or ""),
                ]
            )
        for item in page_context.get("affordances", []) or []:
            if not isinstance(item, dict):
                continue
            signals = {str(signal) for signal in item.get("signals", []) or []}
            if "overlay_child" not in signals:
                continue
            values.extend(
                [
                    str(item.get("label") or ""),
                    str(item.get("description") or ""),
                    str(item.get("selector") or ""),
                ]
            )
        snapshot = page_context.get("snapshot")
        if isinstance(snapshot, dict):
            for item in snapshot.get("targets", []) or []:
                if not isinstance(item, dict):
                    continue
                signals = {str(signal) for signal in item.get("signals", []) or []}
                if str(item.get("category") or "") != "overlay" and "overlay_child" not in signals:
                    continue
                values.extend(
                    [
                        str(item.get("label") or ""),
                        str(item.get("description") or ""),
                        str(item.get("selector") or ""),
                    ]
                )

        tokens = {
            token
            for value in values
            for token in re.findall(r"[a-z0-9]+", value.lower())
        }
        return tokens & NUISANCE_OVERLAY_TOKENS

    async def _dismiss_active_overlays(self, *, wait_ms: int = 200) -> bool:
        self._ensure_page_available()

        before_context = await self.describe_current_page()
        if not overlay_obstruction_present(before_context):
            return True

        dismiss_target = overlay_dismiss_target(before_context)
        if dismiss_target:
            try:
                await self._click_target(dismiss_target)
                await self.page.wait_for_timeout(wait_ms)
                after_click_context = await self.describe_current_page()
                if overlay_obstruction_reduced(before_context, after_click_context):
                    self._remember_dismissed_overlay_targets(
                        page_context=before_context,
                        dismiss_target=dismiss_target,
                    )
                    return True
            except Exception:  # noqa: BLE001
                pass

        await self.page.keyboard.press("Escape")
        await self.page.wait_for_timeout(wait_ms)
        self._last_ready_url = None
        self._last_ready_at = None
        self._invalidate_observation_cache()
        after_escape_context = await self.describe_current_page()
        if overlay_obstruction_reduced(before_context, after_escape_context):
            self._remember_dismissed_overlay_targets(
                page_context=before_context,
                dismiss_target=dismiss_target or "",
            )
            return True
        return False

    async def _probe_dynamic_affordances(
        self,
        *,
        baseline_payload: dict[str, Any],
        affordances: list[AffordanceSummary],
        limit: int,
    ) -> tuple[list[AffordanceSummary], list[OverlayStateSummary]]:
        self._ensure_page_available()

        baseline_keys = {
            raw_candidate_identity(candidate)
            for candidate in baseline_payload.get("candidates", [])
        }
        starting_url = self.page.url.rstrip("/")
        dynamic_affordances: list[AffordanceSummary] = []
        overlay_states: list[OverlayStateSummary] = []
        wait_ms = max(0, self._settings.dynamic_affordance_probe_wait_ms)

        for affordance in select_probe_candidates(affordances):
            locator = self.page.locator(affordance.selector)
            try:
                if await locator.count() == 0:
                    continue

                candidate = locator.first
                if not await candidate.is_visible():
                    continue
                if await candidate.is_disabled():
                    continue

                await candidate.scroll_into_view_if_needed()
                await candidate.click(timeout=1_500)
                await self.page.wait_for_timeout(wait_ms)

                if self.page.url.rstrip("/") != starting_url:
                    try:
                        await self.page.go_back(wait_until="domcontentloaded")
                        await self._wait_for_page_ready()
                    except Exception:  # noqa: BLE001
                        pass
                    continue

                probed_payload = await self._scan_affordance_payload()
                revealed_candidates = raw_candidates_without_known(
                    probed_payload.get("candidates"),
                    baseline_keys,
                )
                revealed_affordances = summarize_affordances(
                    revealed_candidates,
                    limit=limit,
                    source_override="dynamic",
                    trigger=affordance,
                )
                if not revealed_affordances and not probed_payload.get("overlays"):
                    continue

                dynamic_affordances = merge_affordances(
                    dynamic_affordances,
                    revealed_affordances,
                    limit=limit,
                )
                overlay_state = summarize_overlay_state(
                    trigger=affordance,
                    revealed_affordances=revealed_affordances,
                    raw_overlays=probed_payload.get("overlays"),
                    wait_ms=wait_ms,
                )
                if overlay_state is not None:
                    overlay_states.append(overlay_state)
            except Exception:  # noqa: BLE001
                continue
            finally:
                try:
                    await self.page.keyboard.press("Escape")
                    reset_delay_ms = max(0, self._settings.dynamic_affordance_reset_delay_ms)
                    if reset_delay_ms > 0:
                        await self.page.wait_for_timeout(reset_delay_ms)
                except Exception:  # noqa: BLE001
                    pass

        return dynamic_affordances, overlay_states

    async def _scan_affordance_payload(self) -> dict[str, Any]:
        self._ensure_page_available()

        try:
            payload = await self.page.evaluate(AFFORDANCE_SCAN_SCRIPT, {"candidateLimit": 180})
        except Exception:  # noqa: BLE001
            return {"candidates": [], "overlays": []}

        if not isinstance(payload, dict):
            return {"candidates": [], "overlays": []}
        return payload

    async def _collect_visible_texts(self, selector: str, *, limit: int) -> list[str]:
        self._ensure_page_available()

        locator = self.page.locator(selector)
        items: list[str] = []
        count = min(await locator.count(), limit)
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                label = " ".join((await candidate.inner_text()).split())
                if label and label not in items:
                    items.append(label)
            except Exception:  # noqa: BLE001
                continue
        return items

    async def _collect_visible_labels(self, selector: str, *, limit: int) -> list[str]:
        self._ensure_page_available()

        locator = self.page.locator(selector)
        items: list[str] = []
        count = min(await locator.count(), limit)
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                label = (
                    await candidate.get_attribute("aria-label")
                    or await candidate.get_attribute("value")
                    or await candidate.inner_text()
                    or ""
                )
                normalized = " ".join(label.split())
                if normalized and normalized not in items:
                    items.append(normalized)
            except Exception:  # noqa: BLE001
                continue
        return items

    async def _collect_visible_links(self, *, limit: int) -> list[dict[str, str]]:
        self._ensure_page_available()

        locator = self.page.locator("a[href]")
        items: list[dict[str, str]] = []
        count = min(await locator.count(), limit)
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                href = await candidate.get_attribute("href")
                label = " ".join((await candidate.inner_text()).split())
                if not href:
                    continue
                items.append({"label": label or href, "href": href})
            except Exception:  # noqa: BLE001
                continue
        return items

    async def _collect_visible_inputs(self, *, limit: int) -> list[dict[str, str]]:
        self._ensure_page_available()

        locator = self.page.locator("input, textarea, select")
        items: list[dict[str, str]] = []
        count = min(await locator.count(), limit)
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                tag_name = await candidate.evaluate("el => el.tagName.toLowerCase()")
                input_type = await candidate.get_attribute("type") or tag_name
                name = await candidate.get_attribute("name")
                placeholder = await candidate.get_attribute("placeholder")
                element_id = await candidate.get_attribute("id")
                selector = self._selector_hint(
                    tag_name=tag_name,
                    input_type=input_type,
                    name=name,
                    element_id=element_id,
                    placeholder=placeholder,
                )
                label = placeholder or name or input_type or tag_name
                items.append(
                    {
                        "label": label,
                        "selector": selector,
                        "type": input_type,
                    }
                )
            except Exception:  # noqa: BLE001
                continue
        return items

    def _selector_hint(
        self,
        *,
        tag_name: str,
        input_type: str,
        name: str | None,
        element_id: str | None,
        placeholder: str | None,
    ) -> str:
        if element_id:
            return f"#{element_id}"
        if name:
            return f'{tag_name}[name="{name}"]'
        if tag_name == "input" and input_type:
            return f'input[type="{input_type}"]'
        if placeholder:
            return f'{tag_name}[placeholder="{placeholder}"]'
        return tag_name

    async def _click_best_matching_target(self, target: str) -> ActionResolution | None:
        self._ensure_page_available()

        normalized_target = self._normalize_click_label(target)
        if not normalized_target:
            return None

        candidates = self.page.locator(BUTTON_LIKE_SELECTOR)
        count = min(await candidates.count(), 250)
        for index in range(count):
            candidate = candidates.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                label = (
                    await candidate.get_attribute("aria-label")
                    or await candidate.get_attribute("value")
                    or await candidate.inner_text()
                    or ""
                )
                if not self._click_labels_match(normalized_target, label):
                    continue
                await candidate.scroll_into_view_if_needed()
                return await self._click_locator_with_handoff(
                    candidate,
                    target=target,
                    selector=f"button_like[{index}]",
                    strategy="fuzzy_button_match",
                )
            except Exception:  # noqa: BLE001
                continue

        return None

    async def _start_frame_loop(
        self,
        *,
        page_lock: asyncio.Lock,
        callbacks: BrowserRunCallbacks,
    ) -> None:
        if self.screenshot_interval_seconds <= 0 or self._frame_loop_active:
            return

        self._frame_loop_active = True
        self._frame_task = asyncio.create_task(
            self._frame_loop(page_lock=page_lock, callbacks=callbacks)
        )

    async def _stop_frame_loop(self) -> None:
        self._frame_loop_active = False
        if self._frame_task is None:
            return

        self._frame_task.cancel()
        try:
            await self._frame_task
        except asyncio.CancelledError:
            pass
        finally:
            self._frame_task = None

    async def _frame_loop(
        self,
        *,
        page_lock: asyncio.Lock,
        callbacks: BrowserRunCallbacks,
    ) -> None:
        while self._frame_loop_active:
            await asyncio.sleep(self.screenshot_interval_seconds)
            if self.page is None or self.page.is_closed():
                continue
            acquired = False
            try:
                await asyncio.wait_for(page_lock.acquire(), timeout=0.01)
                acquired = True
                await callbacks.on_capture_frame()
            except Exception:  # noqa: BLE001
                continue
            finally:
                if acquired:
                    page_lock.release()

    async def _scroll_page(self, delta_y: int) -> None:
        self._ensure_page_available()
        try:
            await self._wait_for_page_ready()
            await self.page.mouse.wheel(0, delta_y)
            await self.page.wait_for_timeout(150)
        except Exception as exc:  # noqa: BLE001
            raise self._normalize_page_error(exc, action="scrolling") from exc

    async def _route_nonessential_request(self, route) -> None:
        request = route.request
        url = request.url.lower()
        low_impact = self._is_low_impact_media_site() or self._is_low_impact_media_site(request.url)
        if request.resource_type == "media":
            await route.abort()
            return
        if low_impact and request.resource_type in {"image", "font"}:
            await route.abort()
            return
        if any(token in url for token in ("googlevideo.com/videoplayback", "doubleclick.net", "/api/stats/")):
            await route.abort()
            return
        if low_impact and any(
            token in url
            for token in (
                "youtube.com/generate_204",
                "youtube.com/youtubei/v1/log_event",
                "play.google.com/log",
                "ytimg.com/vi/",
                "i.ytimg.com/vi/",
                "ggpht.com",
            )
        ):
            await route.abort()
            return
        await route.continue_()

    async def _route_guarded_request(self, route) -> None:
        request = route.request
        if self._is_ssrf_blocked(request.url):
            await route.abort()
            return
        await self._route_nonessential_request(route)

    async def _navigate_with_recovery(self, url: str, *, action: str, max_attempts: int = 2) -> bool:
        self._assert_url_allowed(url, action=action)
        recovered = False
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            self._ensure_page_available()
            try:
                await self.page.goto(url, wait_until="domcontentloaded")
                await self._wait_for_page_ready()
                return recovered
            except Exception as exc:  # noqa: BLE001
                normalized = self._normalize_page_error(exc, action=action)
                last_exc = normalized
                if attempt >= max_attempts or not self._is_page_crash_error(normalized):
                    raise normalized from exc
                await self._recreate_page_after_crash()
                recovered = True

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Navigation to {url} did not complete.")

    async def _recreate_page_after_crash(self) -> None:
        if self.context is None:
            raise RuntimeError("Browser context is unavailable for page recovery.")
        previous_page = self.page
        if previous_page is not None and not previous_page.is_closed() and self._owns_page:
            try:
                await previous_page.close()
            except Exception:  # noqa: BLE001
                pass
        if self.profile.mode == "attached":
            self.page, self._owns_page = await self._select_attached_page(excluded_pages={previous_page})
        else:
            self.page = await self.context.new_page()
            self._owns_page = True
        self._last_ready_url = None
        self._last_ready_at = None
        self._invalidate_observation_cache()

    async def _wait_for_page_ready(self) -> None:
        self._ensure_page_available()
        current_url = self.page.url.rstrip("/")
        low_impact = self._is_low_impact_media_site(current_url)
        cache_window_seconds = max(0.0, self._settings.page_ready_cache_window_seconds)
        if (
            current_url
            and self._last_ready_url == current_url
            and self._last_ready_at is not None
            and (perf_counter() - self._last_ready_at) < cache_window_seconds
        ):
            return
        try:
            await self.page.wait_for_load_state("domcontentloaded")
            if low_impact:
                try:
                    await self.page.wait_for_function(LOW_IMPACT_PAGE_READY_CHECK_SCRIPT, timeout=900)
                except PlaywrightTimeoutError:
                    fallback_delay_ms = min(120, max(0, self._settings.low_impact_page_ready_fallback_delay_ms))
                    if fallback_delay_ms > 0:
                        await self.page.wait_for_timeout(fallback_delay_ms)
                settle_delay_ms = min(40, max(0, self._settings.low_impact_page_ready_delay_ms))
                if settle_delay_ms > 0:
                    await self.page.wait_for_timeout(settle_delay_ms)
            else:
                try:
                    await self.page.wait_for_load_state("load", timeout=5_000)
                except PlaywrightTimeoutError:
                    pass

                try:
                    await self.page.wait_for_function(PAGE_READY_CHECK_SCRIPT, timeout=4_500)
                except PlaywrightTimeoutError:
                    fallback_delay_ms = max(0, self._settings.page_ready_fallback_delay_ms)
                    if fallback_delay_ms > 0:
                        await self.page.wait_for_timeout(fallback_delay_ms)

                settle_delay_ms = max(0, self._settings.page_ready_post_load_delay_ms)
                if settle_delay_ms > 0:
                    await self.page.wait_for_timeout(settle_delay_ms)
            self._last_ready_url = self.page.url.rstrip("/")
            self._last_ready_at = perf_counter()
        except Exception as exc:  # noqa: BLE001
            raise self._normalize_page_error(exc, action="waiting for the page to finish loading") from exc

    async def _body_text(self, *, max_chars: int = 2600) -> str:
        self._ensure_page_available()
        char_limit = max(600, max_chars)
        try:
            raw_text = await self.page.evaluate(
                """
                ({ maxChars }) => {
                    const body = document.body;
                    if (!body) {
                        return "";
                    }
                    const value = (body.textContent || "").replace(/\\s+/g, " ").trim();
                    return value.length > maxChars ? value.slice(0, maxChars) : value;
                }
                """,
                {"maxChars": char_limit},
            )
        except Exception:
            locator = self.page.locator("body")
            raw_text = (await locator.text_content()) or ""

        return " ".join(str(raw_text).split())

    def _ensure_page_available(self) -> None:
        if self.page is None:
            raise RuntimeError("Runner page is unavailable.")
        if self.page.is_closed():
            raise RuntimeError("The browser page is closed.")

    def _normalize_click_label(self, value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    def _is_page_crash_error(self, exc: Exception) -> bool:
        lowered = str(exc).lower()
        return "target crashed" in lowered or "page crashed" in lowered

    def _normalize_browser_channel(self, value: str | None) -> str | None:
        candidate = (value or "").strip().lower()
        if candidate in {"", "default", "bundled", "headless_shell", "headless-shell"}:
            return None
        return candidate

    def _normalize_profile_mode(self, value: str | None) -> str:
        candidate = (value or "").strip().lower()
        if candidate in {"", "managed", "isolated"}:
            return "managed"
        if candidate in {"attached", "attach", "user"}:
            return "attached"
        raise ValueError(f"Unsupported browser profile mode: {value}")

    async def _select_attached_page(self, *, excluded_pages: set[Page] | None = None) -> tuple[Page, bool]:
        if self.context is None:
            raise RuntimeError("Attached browser mode requires an active browser context.")

        excluded_ids = {id(page) for page in (excluded_pages or set()) if page is not None}
        candidates: list[tuple[tuple[int, int, int, int], Page]] = []
        for index, page in enumerate(self.context.pages):
            if id(page) in excluded_ids:
                continue
            try:
                if page.is_closed():
                    continue
            except Exception:  # noqa: BLE001
                continue

            url = str(getattr(page, "url", "") or "").strip()
            if self._is_internal_attached_page_url(url):
                continue

            focused, visible = await self._probe_attached_page_state(page)
            non_blank = 0 if url in {"", "about:blank"} else 1
            candidates.append(((1 if focused else 0, 1 if visible else 0, non_blank, index), page))

        if candidates:
            _, selected_page = max(candidates, key=lambda item: item[0])
            return selected_page, False

        return await self.context.new_page(), True

    async def _probe_attached_page_state(self, page: Page) -> tuple[bool, bool]:
        try:
            result = await page.evaluate(
                """
                () => ({
                    focused: document.hasFocus(),
                    visibilityState: document.visibilityState,
                })
                """
            )
        except Exception:  # noqa: BLE001
            return False, False

        if not isinstance(result, dict):
            return False, False

        focused = bool(result.get("focused"))
        visibility_state = str(result.get("visibilityState") or "").strip().lower()
        return focused, visibility_state == "visible"

    def _is_internal_attached_page_url(self, url: str) -> bool:
        lowered = url.strip().lower()
        if lowered in {"", "about:blank"}:
            return False
        return lowered.startswith(
            (
                "chrome://",
                "chrome-extension://",
                "chrome-search://",
                "chrome-untrusted://",
                "devtools://",
                "edge://",
            )
        )

    def _invalidate_observation_cache(self) -> None:
        self._affordance_cache_url = None
        self._affordance_cache_ready_at = None
        self._affordance_cache_limit = None
        self._affordance_cache_value = None
        self._snapshot_cache_url = None
        self._snapshot_cache_ready_at = None
        self._snapshot_cache_limit = None
        self._snapshot_cache_value = None

    def _store_affordance_cache(
        self,
        *,
        url: str,
        limit: int,
        value: tuple[list[AffordanceSummary], list[OverlayStateSummary], list[ActiveOverlaySummary]],
    ) -> None:
        self._affordance_cache_url = url
        self._affordance_cache_ready_at = self._last_ready_at
        self._affordance_cache_limit = limit
        self._affordance_cache_value = value

    def _store_snapshot_cache(
        self,
        *,
        url: str,
        limit: int,
        value: PageSnapshot,
    ) -> None:
        self._snapshot_cache_url = url
        self._snapshot_cache_ready_at = self._last_ready_at
        self._snapshot_cache_limit = limit
        self._snapshot_cache_value = value

    def _is_low_impact_media_site(self, url: str | None = None) -> bool:
        candidate = (url or self.site_url or "").strip().lower()
        parsed = urlparse(candidate)
        host = parsed.netloc.lower()
        path = parsed.path.lower()
        if host.endswith(("youtube.com", "m.youtube.com")):
            return path == "/watch" or path.startswith("/watch") or path.startswith("/live")
        if host.endswith("youtu.be"):
            return True
        if host.endswith(("twitch.tv", "www.twitch.tv")):
            return True
        return False

    def _assert_url_allowed(self, url: str, *, action: str) -> None:
        if self._is_ssrf_blocked(url):
            raise ValueError(f"Blocked navigation to private network target while {action}: {url}")

    def _is_ssrf_blocked(self, url: str) -> bool:
        if not self._settings.browser_ssrf_protection_enabled:
            return False

        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"}:
            return False

        host = (parsed.hostname or "").strip().lower()
        if not host:
            return False

        host_key = self._host_key(parsed.hostname or "", parsed.port, scheme=scheme)
        if host_key in self._allowed_host_keys():
            return False

        cached = self._ssrf_host_cache.get(host_key)
        if cached is not None:
            return cached

        blocked = self._host_is_private(host)
        self._ssrf_host_cache[host_key] = blocked
        return blocked

    def _allowed_host_keys(self) -> set[str]:
        keys: set[str] = set()
        for candidate in [self.site_url, self.page.url if self.page is not None else ""]:
            parsed = urlparse(candidate or "")
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
                continue
            keys.add(self._host_key(parsed.hostname, parsed.port, scheme=parsed.scheme))
        return keys

    def _host_is_private(self, host: str) -> bool:
        lowered = host.strip().lower()
        if lowered in {"localhost", "localhost.localdomain"} or lowered.endswith(".local"):
            return True

        try:
            ip_value = ipaddress.ip_address(lowered)
        except ValueError:
            try:
                infos = socket.getaddrinfo(lowered, None, type=socket.SOCK_STREAM)
            except socket.gaierror:
                return False
            for info in infos:
                candidate = info[4][0]
                try:
                    ip_value = ipaddress.ip_address(candidate)
                except ValueError:
                    continue
                if self._ip_is_private(ip_value):
                    return True
            return False
        return self._ip_is_private(ip_value)

    def _ip_is_private(self, value: ipaddress._BaseAddress) -> bool:
        return (
            value.is_private
            or value.is_loopback
            or value.is_link_local
            or value.is_reserved
            or value.is_multicast
            or value.is_unspecified
        )

    def _host_key(self, host: str, port: int | None, *, scheme: str) -> str:
        default_port = 443 if scheme.lower() == "https" else 80
        resolved_port = port if port is not None else default_port
        return f"{host.strip().lower()}:{resolved_port}"

    def _is_explicit_locator(self, value: str) -> bool:
        trimmed = value.strip()
        if not trimmed:
            return False
        if trimmed.startswith(("css=", "text=", "xpath=")):
            return True
        if trimmed.startswith("#") and len(trimmed) > 1 and re.match(r"[A-Za-z_:-]", trimmed[1]):
            return True
        if trimmed.startswith(".") and len(trimmed) > 1 and re.match(r"[A-Za-z_-]", trimmed[1]):
            return True
        if trimmed.startswith("["):
            return True
        return bool(
            re.match(
                r"^(input|textarea|select|button|a|div|span|form|main|section|article|tp-yt-paper-button)([.#:\[ >].*)?$",
                trimmed,
            )
        )

    def _click_labels_match(self, normalized_target: str, candidate_label: str) -> bool:
        normalized_candidate = self._normalize_click_label(candidate_label)
        if not normalized_candidate:
            return False
        if normalized_candidate == normalized_target:
            return True

        target_core = {
            token for token in normalized_target.split() if token not in CLICK_LABEL_FILLER_TOKENS
        }
        candidate_core = {
            token for token in normalized_candidate.split() if token not in CLICK_LABEL_FILLER_TOKENS
        }
        if not target_core or not candidate_core:
            return False
        return target_core == candidate_core or candidate_core.issubset(target_core)

    def _normalize_page_error(self, exc: Exception, *, action: str) -> Exception:
        message = str(exc).strip()
        lowered = message.lower()
        if "target crashed" in lowered or "page crashed" in lowered:
            return RuntimeError(
                f"The browser page crashed while {action}. The page was likely still rendering or became unstable."
            )
        if "page closed" in lowered or "has been closed" in lowered:
            return RuntimeError(f"The browser page closed while {action}.")
        return exc
