from __future__ import annotations

import re
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Awaitable, Callable, Literal, Protocol
from urllib.parse import urljoin, urlparse

from backend.agents.browser_agent import AgentDecision
from backend.browser.overlay_utils import (
    OVERLAY_OBSTRUCTION_TOKENS,
    overlay_dismiss_target,
    overlay_obstruction_present,
    overlay_obstruction_reduced,
)


RecoveryFailureMode = Literal[
    "affordance_miss",
    "hidden_control",
    "delayed_overlay",
    "navigation_stale",
    "result_selection_failed",
    "submit_confirmation",
    "login_modal",
    "page_not_ready",
    "unknown",
]
RecoveryPlaybook = Literal[
    "explorer_search",
    "login_modal",
    "submit_confirm",
    "navigation_realign",
    "generic",
]
RecoveryStrategy = Literal[
    "known_direct_route",
    "trigger_search_type",
    "retry_original_action",
    "dismiss_overlay",
    "wait_short",
    "scroll_and_retry",
    "activate_login_entrypoint",
    "click_submit",
    "keyboard_submit",
    "reload_page",
    "go_back",
]
RecoveryStatus = Literal["classified", "attempting", "applied", "failed", "escalated"]
RecoveryLog = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]

ADDRESS_PATTERN = re.compile(r"0x[a-fA-F0-9]{40,}")
LOGIN_TOKENS = ("sign in", "log in", "login", "continue with", "oauth", "google")
SUBMIT_LABELS = ("submit", "continue", "save", "confirm", "search", "apply")


class RecoveryRunnerContext(Protocol):
    page: Any
    site_url: str

    async def describe_current_page(self) -> dict[str, Any]: ...

    async def _wait_for_page_ready(self) -> None: ...

    async def _scroll_page(self, delta_y: int) -> None: ...

    async def _open_target(self, target: str): ...

    async def _click_target(self, target: str): ...

    async def _type_target(self, target: str, text_value: str): ...


@dataclass(slots=True)
class RecoveryClassification:
    failure_mode: RecoveryFailureMode
    failure_category: str
    playbook: RecoveryPlaybook
    reason: str
    query: str | None = None
    primary_target: str | None = None
    signals: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RecoveryPlan:
    strategy: RecoveryStrategy
    reason: str
    target: str = ""
    text: str = ""
    wait_ms: int = 0


@dataclass(slots=True)
class StructuredRecoveryOutcome:
    recovered: bool
    escalated: bool
    failure_mode: RecoveryFailureMode
    failure_category: str
    playbook: RecoveryPlaybook
    strategy: RecoveryStrategy | None = None
    reason: str = ""
    attempted_strategies: list[str] = field(default_factory=list)


class StructuredRecoveryEngine:
    def __init__(
        self,
        runner: RecoveryRunnerContext,
        *,
        max_recovery_window_ms: int = 2_500,
        max_strategy_attempts: int = 3,
    ) -> None:
        self.runner = runner
        self.max_recovery_window_ms = max_recovery_window_ms
        self.max_strategy_attempts = max_strategy_attempts

    async def attempt(
        self,
        *,
        goal: str,
        stop_condition: str,
        decision: AgentDecision,
        error: Exception,
        log: RecoveryLog,
        recovery_attempt: int,
    ) -> StructuredRecoveryOutcome:
        page_context = await self.runner.describe_current_page()
        classification = self.classify(
            goal=goal,
            stop_condition=stop_condition,
            decision=decision,
            error=error,
            page_context=page_context,
        )
        await log(
            "warning",
            (
                f"Recovery classified the failed {decision.action} action as {classification.failure_mode} "
                f"using the {classification.playbook} playbook."
            ),
            self._metadata(
                classification=classification,
                status="classified",
                recovery_attempt=recovery_attempt,
            ),
        )

        plans = self.select_strategies(
            classification=classification,
            page_context=page_context,
            decision=decision,
        )
        if not plans:
            outcome = StructuredRecoveryOutcome(
                recovered=False,
                escalated=True,
                failure_mode=classification.failure_mode,
                failure_category=classification.failure_category,
                playbook=classification.playbook,
                reason="No safe structured recovery strategy was available.",
            )
            await log(
                "error",
                "Recovery could not find a safe strategy and is escalating to the operator.",
                self._metadata(
                    classification=classification,
                    status="escalated",
                    recovery_attempt=recovery_attempt,
                    reason=outcome.reason,
                ),
            )
            return outcome

        started_at = perf_counter()
        attempted: list[str] = []
        last_error = classification.reason
        for index, plan in enumerate(plans[: self.max_strategy_attempts], start=1):
            if int((perf_counter() - started_at) * 1000) >= self.max_recovery_window_ms:
                last_error = (
                    f"Structured recovery hit its {self.max_recovery_window_ms}ms budget window before another attempt."
                )
                break

            attempted.append(plan.strategy)
            await log(
                "info",
                f"Recovery attempt {recovery_attempt}.{index}: {plan.strategy}.",
                self._metadata(
                    classification=classification,
                    status="attempting",
                    strategy=plan.strategy,
                    recovery_attempt=recovery_attempt,
                    strategy_index=index,
                    reason=plan.reason,
                ),
            )
            try:
                await self._apply_strategy(plan=plan, decision=decision)
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                await log(
                    "warning",
                    f"Recovery strategy {plan.strategy} did not resolve the issue: {exc}",
                    self._metadata(
                        classification=classification,
                        status="failed",
                        strategy=plan.strategy,
                        recovery_attempt=recovery_attempt,
                        strategy_index=index,
                        reason=str(exc),
                    ),
                )
                continue

            outcome = StructuredRecoveryOutcome(
                recovered=True,
                escalated=False,
                failure_mode=classification.failure_mode,
                failure_category=classification.failure_category,
                playbook=classification.playbook,
                strategy=plan.strategy,
                reason=plan.reason,
                attempted_strategies=attempted,
            )
            await log(
                "success",
                (
                    f"Recovery applied {plan.strategy} via the {classification.playbook} playbook "
                    "and will continue from the updated page state."
                ),
                self._metadata(
                    classification=classification,
                    status="applied",
                    strategy=plan.strategy,
                    recovery_attempt=recovery_attempt,
                    strategy_index=index,
                    reason=plan.reason,
                ),
            )
            return outcome

        outcome = StructuredRecoveryOutcome(
            recovered=False,
            escalated=True,
            failure_mode=classification.failure_mode,
            failure_category=classification.failure_category,
            playbook=classification.playbook,
            reason=last_error,
            attempted_strategies=attempted,
        )
        await log(
            "error",
            "Structured recovery exhausted its bounded strategies and is escalating to the operator.",
            self._metadata(
                classification=classification,
                status="escalated",
                recovery_attempt=recovery_attempt,
                reason=last_error,
                attempted_strategies=attempted,
            ),
        )
        return outcome

    def classify(
        self,
        *,
        goal: str,
        stop_condition: str,
        decision: AgentDecision,
        error: Exception,
        page_context: dict[str, Any],
    ) -> RecoveryClassification:
        message = str(error).strip()
        lowered = message.lower()
        combined = " ".join(
            part
            for part in [goal, stop_condition, decision.target, decision.text, decision.reason, message]
            if part
        ).lower()
        query = _extract_query(goal, stop_condition, decision)
        site_host = urlparse(self.runner.site_url).netloc.lower()
        has_overlay_obstruction = overlay_obstruction_present(page_context)
        has_results = any(
            str(item.get("type", "")).strip().lower() == "result"
            for item in page_context.get("affordances", []) or []
        )
        login_target = _match_label(
            page_context=page_context,
            candidates=LOGIN_TOKENS,
        )
        submit_target = _match_label(
            page_context=page_context,
            candidates=SUBMIT_LABELS,
        )
        signals: list[str] = []

        if query is not None and (
            site_host.endswith("suiscan.xyz")
            or any(token in combined for token in {"address", "account", "object", "txn", "transaction", "search"})
            or _has_search_affordance(page_context)
        ):
            if has_results:
                return RecoveryClassification(
                    failure_mode="result_selection_failed",
                    failure_category="affordance_miss",
                    playbook="explorer_search",
                    reason="A search-style flow exposed results but the target record was not selected.",
                    query=query,
                    primary_target=decision.target or "Search",
                    signals=["result_list_visible"],
                )
            if has_overlay_obstruction:
                signals.append("overlay_visible")
                failure_mode: RecoveryFailureMode = "delayed_overlay"
                category = "hidden_element"
                reason = "The page exposes delayed overlays or revealed inputs behind a search trigger."
            else:
                failure_mode = "affordance_miss"
                category = "affordance_miss"
                reason = "The mission looks like an explorer search flow that can be recovered deterministically."
            return RecoveryClassification(
                failure_mode=failure_mode,
                failure_category=category,
                playbook="explorer_search",
                reason=reason,
                query=query,
                primary_target=decision.target or "Search",
                signals=signals,
            )

        if login_target is not None or any(token in combined for token in LOGIN_TOKENS):
            if has_overlay_obstruction or any(token in lowered for token in OVERLAY_OBSTRUCTION_TOKENS):
                failure_mode = "hidden_control"
                category = "hidden_element"
                reason = "A login entrypoint exists but the control is hidden behind a modal or collapsed surface."
            else:
                failure_mode = "login_modal"
                category = "affordance_miss"
                reason = "The page exposes a login flow that can be recovered by activating the auth entrypoint."
            return RecoveryClassification(
                failure_mode=failure_mode,
                failure_category=category,
                playbook="login_modal",
                reason=reason,
                primary_target=login_target or decision.target,
            )

        if submit_target is not None and (
            decision.action == "type"
            or _looks_submit_intent(decision.target)
            or any(token in combined for token in {"submit", "save", "confirm", "apply"})
        ):
            return RecoveryClassification(
                failure_mode="submit_confirmation",
                failure_category="action_failed",
                playbook="submit_confirm",
                reason="The page still exposes a submit path that can be tried before escalating.",
                primary_target=submit_target,
            )

        if "expected hostname" in lowered or "expected path" in lowered or "navigation" in lowered:
            return RecoveryClassification(
                failure_mode="navigation_stale",
                failure_category="navigation_mismatch",
                playbook="navigation_realign",
                reason="Navigation drifted from the intended target and can be realigned deterministically.",
                primary_target=decision.target,
            )

        if any(token in lowered for token in {"page is not ready", "page body is empty", "waiting for the page"}):
            return RecoveryClassification(
                failure_mode="page_not_ready",
                failure_category="page_not_ready",
                playbook="generic",
                reason="The page appears to still be loading or was not stable when the action ran.",
                primary_target=decision.target,
            )

        if has_overlay_obstruction or any(token in lowered for token in OVERLAY_OBSTRUCTION_TOKENS):
            return RecoveryClassification(
                failure_mode="hidden_control",
                failure_category="hidden_element",
                playbook="generic",
                reason="The target likely exists but is hidden, covered, or disabled.",
                primary_target=decision.target,
            )

        if "could not click target" in lowered or "could not type into target" in lowered:
            return RecoveryClassification(
                failure_mode="affordance_miss",
                failure_category="affordance_miss",
                playbook="generic",
                reason="The target was not resolved and needs a different recovery tactic before retrying.",
                primary_target=decision.target,
            )

        return RecoveryClassification(
            failure_mode="unknown",
            failure_category="action_failed",
            playbook="generic",
            reason=message or "The failure did not match a known recovery signature.",
            primary_target=decision.target,
        )

    def select_strategies(
        self,
        *,
        classification: RecoveryClassification,
        page_context: dict[str, Any],
        decision: AgentDecision,
    ) -> list[RecoveryPlan]:
        if classification.playbook == "explorer_search":
            return self._explorer_search_plans(classification, page_context, decision)
        if classification.playbook == "login_modal":
            return self._login_modal_plans(classification, page_context, decision)
        if classification.playbook == "submit_confirm":
            return self._submit_confirm_plans(classification, page_context, decision)
        if classification.playbook == "navigation_realign":
            return self._navigation_realign_plans(classification, decision)
        return self._generic_plans(classification, page_context, decision)

    def _explorer_search_plans(
        self,
        classification: RecoveryClassification,
        page_context: dict[str, Any],
        decision: AgentDecision,
    ) -> list[RecoveryPlan]:
        plans: list[RecoveryPlan] = []
        query = classification.query
        if query:
            direct_route = _known_explorer_route(self.runner.site_url, query)
            if direct_route is not None:
                plans.append(
                    RecoveryPlan(
                        strategy="known_direct_route",
                        target=direct_route,
                        reason="The mission includes an on-chain identifier that maps cleanly to a known explorer route.",
                    )
                )
        search_target = _search_surface_target(page_context, decision)
        if query and search_target:
            plans.append(
                RecoveryPlan(
                    strategy="trigger_search_type",
                    target=search_target,
                    text=query,
                    reason="The page exposes a search surface, so retrying through the search playbook is safer than fuzzier clicks.",
                )
            )
        if query:
            plans.append(
                RecoveryPlan(
                    strategy="keyboard_submit",
                    text=query,
                    wait_ms=600,
                    reason="Submitting the current search surface can reveal delayed explorer results.",
                )
            )
        plans.append(
            RecoveryPlan(
                strategy="wait_short",
                wait_ms=700,
                reason="Explorer overlays often reveal inputs or results after a short delay.",
            )
        )
        return plans

    def _login_modal_plans(
        self,
        classification: RecoveryClassification,
        page_context: dict[str, Any],
        decision: AgentDecision,
    ) -> list[RecoveryPlan]:
        plans: list[RecoveryPlan] = []
        if _visible_auth_inputs_present(page_context):
            plans.append(
                RecoveryPlan(
                    strategy="wait_short",
                    wait_ms=200,
                    reason="The auth form is already visible, so recovery should keep it open and replan around the credential fields.",
                )
            )
            return plans
        if overlay_obstruction_present(page_context):
            plans.append(
                RecoveryPlan(
                    strategy="dismiss_overlay",
                    wait_ms=200,
                    reason="Closing an obstructing overlay is the safest first step before retrying login controls.",
                )
            )
        login_target = classification.primary_target or _match_label(page_context=page_context, candidates=LOGIN_TOKENS)
        if login_target:
            plans.append(
                RecoveryPlan(
                    strategy="activate_login_entrypoint",
                    target=login_target,
                    reason="The page exposes a recognizable auth entrypoint that can be activated directly.",
                )
            )
        if decision.target:
            plans.append(
                RecoveryPlan(
                    strategy="retry_original_action",
                    reason="Retrying the original login action is reasonable after the modal state changes.",
                )
            )
        return plans

    def _submit_confirm_plans(
        self,
        classification: RecoveryClassification,
        page_context: dict[str, Any],
        decision: AgentDecision,
    ) -> list[RecoveryPlan]:
        plans: list[RecoveryPlan] = []
        if classification.primary_target:
            plans.append(
                RecoveryPlan(
                    strategy="click_submit",
                    target=classification.primary_target,
                    reason="A submit-like button is still visible, so clicking it is the highest-confidence recovery.",
                )
            )
        plans.append(
            RecoveryPlan(
                strategy="keyboard_submit",
                wait_ms=500,
                reason="Pressing Enter is a bounded fallback for forms that bind submit to keyboard activation.",
            )
        )
        if decision.target:
            plans.append(
                RecoveryPlan(
                    strategy="wait_short",
                    wait_ms=600,
                    reason="A short wait gives submit-confirm transitions a chance to settle before escalation.",
                )
            )
        return plans

    def _navigation_realign_plans(
        self,
        classification: RecoveryClassification,
        decision: AgentDecision,
    ) -> list[RecoveryPlan]:
        plans: list[RecoveryPlan] = []
        if decision.target:
            plans.append(
                RecoveryPlan(
                    strategy="retry_original_action" if decision.action in {"open", "click"} else "reload_page",
                    reason="The intended navigation target is explicit enough to retry deterministically.",
                )
            )
        plans.append(
            RecoveryPlan(
                strategy="reload_page",
                reason="Reloading can repair a stale or partially navigated page state.",
            )
        )
        plans.append(
            RecoveryPlan(
                strategy="go_back",
                reason="Going back can restore a stable page when navigation drifted unexpectedly.",
            )
        )
        return plans

    def _generic_plans(
        self,
        classification: RecoveryClassification,
        page_context: dict[str, Any],
        decision: AgentDecision,
    ) -> list[RecoveryPlan]:
        plans: list[RecoveryPlan] = []
        if classification.failure_mode in {"hidden_control", "delayed_overlay"} or overlay_obstruction_present(
            page_context
        ):
            plans.append(
                RecoveryPlan(
                    strategy="dismiss_overlay",
                    wait_ms=200,
                    reason="Dismissing overlays is the safest recovery for hidden or delayed controls.",
                )
            )
            plans.append(
                RecoveryPlan(
                    strategy="wait_short",
                    wait_ms=600,
                    reason="A short wait can let revealed controls settle before another interaction.",
                )
            )
        if decision.target:
            plans.append(
                RecoveryPlan(
                    strategy="scroll_and_retry",
                    reason="Scrolling can reveal targets that were just outside the viewport before retrying the action.",
                )
            )
            plans.append(
                RecoveryPlan(
                    strategy="retry_original_action",
                    reason="Retrying once after changing the page state is a bounded generic fallback.",
                )
            )
        elif classification.failure_mode == "page_not_ready":
            plans.append(
                RecoveryPlan(
                    strategy="wait_short",
                    wait_ms=900,
                    reason="The page still appears unstable, so waiting briefly is the least risky recovery.",
                )
            )
            plans.append(
                RecoveryPlan(
                    strategy="reload_page",
                    reason="Reloading can re-stabilize a page that never became ready.",
                )
            )
        return plans

    async def _apply_strategy(
        self,
        *,
        plan: RecoveryPlan,
        decision: AgentDecision,
    ) -> None:
        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        if plan.strategy == "known_direct_route":
            await self.runner._open_target(plan.target)
            return
        if plan.strategy == "trigger_search_type":
            await self.runner._type_target(plan.target or "Search", plan.text)
            return
        if plan.strategy == "retry_original_action":
            await self._retry_original_action(decision)
            return
        if plan.strategy == "dismiss_overlay":
            dismiss_helper = getattr(self.runner, "_dismiss_active_overlays", None)
            if callable(dismiss_helper):
                dismissed = await dismiss_helper(wait_ms=plan.wait_ms or 200)
                if not dismissed:
                    raise RuntimeError("The obstructing overlay remained open after close attempts.")
                return
            await self._dismiss_overlay(wait_ms=plan.wait_ms or 200)
            return
        if plan.strategy == "wait_short":
            await page.wait_for_timeout(plan.wait_ms or 600)
            return
        if plan.strategy == "scroll_and_retry":
            await self.runner._scroll_page(520)
            await self._retry_original_action(decision)
            return
        if plan.strategy == "activate_login_entrypoint":
            await self.runner._click_target(plan.target)
            return
        if plan.strategy == "click_submit":
            await self.runner._click_target(plan.target)
            return
        if plan.strategy == "keyboard_submit":
            await page.keyboard.press("Enter")
            await self.runner._wait_for_page_ready()
            return
        if plan.strategy == "reload_page":
            await page.reload(wait_until="domcontentloaded")
            await self.runner._wait_for_page_ready()
            return
        if plan.strategy == "go_back":
            await page.go_back(wait_until="domcontentloaded")
            await self.runner._wait_for_page_ready()
            return
        raise ValueError(f"Unsupported recovery strategy: {plan.strategy}")

    async def _retry_original_action(self, decision: AgentDecision) -> None:
        action = decision.action.lower()
        if action == "open":
            await self.runner._open_target(decision.target or self.runner.site_url)
            return
        if action == "click":
            await self.runner._click_target(decision.target)
            return
        if action == "type":
            await self.runner._type_target(decision.target, decision.text)
            return
        if action == "scroll":
            await self.runner._scroll_page(520)
            return
        if action == "wait":
            await self.runner.page.wait_for_timeout(600)
            return
        raise ValueError(f"Unsupported original action for recovery: {decision.action}")

    async def _dismiss_overlay(self, *, wait_ms: int) -> None:
        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        before_context = await self.runner.describe_current_page()
        if not overlay_obstruction_present(before_context):
            return

        dismiss_target = overlay_dismiss_target(before_context)
        if dismiss_target:
            try:
                await self.runner._click_target(dismiss_target)
                await page.wait_for_timeout(wait_ms)
                after_click_context = await self.runner.describe_current_page()
                if overlay_obstruction_reduced(before_context, after_click_context):
                    return
            except Exception:  # noqa: BLE001
                pass

        await page.keyboard.press("Escape")
        await page.wait_for_timeout(wait_ms)
        after_escape_context = await self.runner.describe_current_page()
        if overlay_obstruction_reduced(before_context, after_escape_context):
            return
        raise RuntimeError("The obstructing overlay remained open after close attempts.")

    def _metadata(
        self,
        *,
        classification: RecoveryClassification,
        status: RecoveryStatus,
        recovery_attempt: int,
        strategy: RecoveryStrategy | None = None,
        strategy_index: int | None = None,
        reason: str | None = None,
        attempted_strategies: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "event": "recovery",
            "status": status,
            "failure_mode": classification.failure_mode,
            "category": classification.failure_category,
            "playbook": classification.playbook,
            "recovery_attempt": recovery_attempt,
            "budget_window_ms": self.max_recovery_window_ms,
        }
        if strategy is not None:
            payload["strategy"] = strategy
        if strategy_index is not None:
            payload["strategy_index"] = strategy_index
        if reason:
            payload["reason"] = reason
        if classification.query is not None:
            payload["query"] = classification.query
        if attempted_strategies:
            payload["attempted_strategies"] = attempted_strategies
        return payload


def _extract_query(goal: str, stop_condition: str, decision: AgentDecision) -> str | None:
    combined = " ".join(part for part in [decision.text, decision.target, goal, stop_condition] if part)
    match = ADDRESS_PATTERN.search(combined)
    if match is not None:
        return match.group(0)
    text = decision.text.strip()
    return text or None


def _known_explorer_route(site_url: str, query: str) -> str | None:
    host = urlparse(site_url).netloc.lower()
    if ADDRESS_PATTERN.fullmatch(query) and host.endswith("suiscan.xyz"):
        return urljoin("https://suiscan.xyz/", f"mainnet/account/{query}")
    return None


def _has_search_affordance(page_context: dict[str, Any]) -> bool:
    for item in page_context.get("affordances", []) or []:
        signals = {str(signal) for signal in item.get("signals", []) or []}
        if "search_keyword" in signals:
            return True
    return False


def _looks_submit_intent(target: str) -> bool:
    lowered = target.strip().lower()
    return any(token in lowered for token in {"submit", "continue", "save", "confirm", "apply"})


def _search_surface_target(page_context: dict[str, Any], decision: AgentDecision) -> str | None:
    for item in page_context.get("affordances", []) or []:
        signals = {str(signal) for signal in item.get("signals", []) or []}
        if "search_keyword" not in signals:
            continue
        label = str(item.get("label", "")).strip()
        selector = str(item.get("selector", "")).strip()
        if label:
            return label
        if selector:
            return selector
    candidate = decision.target.strip()
    return candidate or None


def _match_label(page_context: dict[str, Any], candidates: tuple[str, ...]) -> str | None:
    lowered_candidates = tuple(candidate.lower() for candidate in candidates)
    affordance_labels = [
        str(item.get("label", "")).strip()
        for item in page_context.get("affordances", []) or []
    ]
    button_labels = [str(item).strip() for item in page_context.get("buttons", []) or []]
    link_labels = [
        str(item.get("label", "")).strip()
        for item in page_context.get("links", []) or []
        if isinstance(item, dict)
    ]
    for label in [*affordance_labels, *button_labels, *link_labels]:
        lowered = label.lower()
        if any(candidate in lowered for candidate in lowered_candidates):
            return label
    return None


def _visible_auth_inputs_present(page_context: dict[str, Any]) -> bool:
    email_like_visible = False
    password_visible = False

    for item in page_context.get("inputs", []) or []:
        if not isinstance(item, dict):
            continue
        haystack = " ".join(
            str(item.get(field, "")).strip()
            for field in ("label", "selector", "type")
        ).lower()
        if not haystack:
            continue
        if any(token in haystack for token in ("email", "username", "user name", "login")):
            email_like_visible = True
        if "password" in haystack:
            password_visible = True

    return email_like_visible and password_visible
