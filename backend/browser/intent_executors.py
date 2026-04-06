from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import parse_qs, urljoin, urlparse


SEARCH_KEYWORDS = {
    "search",
    "find",
    "lookup",
    "query",
    "address",
    "object",
    "txn",
    "transaction",
}
GENERIC_SEARCH_SELECTORS = [
    "input[type='search']",
    "input[placeholder*='search' i]",
    "input[name*='search' i]",
    "input[name='search_query']",
    "[role='searchbox']",
    "[role='combobox'] input",
    "[role='combobox']",
]
AUTOCOMPLETE_SELECTORS = [
    "[role='option']",
    "[role='listbox'] a[href]",
    "[role='menu'] [role='menuitem']",
    "[class*='autocomplete' i] [class*='item' i]",
    "[class*='result' i][role='option']",
    "[class*='result' i] a[href]",
]
SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
    "button[aria-label*='search' i]",
    "button[name*='search' i]",
]
ADDRESS_PATTERN = re.compile(r"0x[a-fA-F0-9]{40,}")


@dataclass(slots=True)
class IntentExecutionResult:
    action: str
    target: str
    intent: str
    strategy: str | None = None
    selector: str | None = None
    resolved_url: str | None = None
    fallback_depth: int = 0
    attempted_selectors: list[str] = field(default_factory=list)
    submitted: bool = False
    selected_result: str | None = None


class RunnerExecutorContext(Protocol):
    page: Any
    site_url: str

    async def describe_current_page(self) -> dict[str, Any]: ...

    async def _wait_for_page_ready(self) -> None: ...

    def _resolve_url(self, target: str) -> str: ...

    def _is_explicit_locator(self, value: str) -> bool: ...

    def _normalize_click_label(self, value: str) -> str: ...

    def _click_labels_match(self, normalized_target: str, candidate_label: str) -> bool: ...

    async def _fill_first_editable(self, locator, value: str) -> bool: ...

    async def _click_locator_with_handoff(
        self,
        locator,
        *,
        target: str,
        selector: str,
        strategy: str,
    ): ...

    async def _open_first_internal_link(self): ...


class IntentExecutor:
    def __init__(
        self,
        runner: RunnerExecutorContext,
        *,
        action: str,
        target: str,
        text: str = "",
    ) -> None:
        self.runner = runner
        self.action = action
        self.target = target
        self.text = text
        self.attempted_selectors: list[str] = []

    def _record_attempt(self, selector: str) -> None:
        if selector and selector not in self.attempted_selectors:
            self.attempted_selectors.append(selector)

    def _result(
        self,
        *,
        intent: str,
        strategy: str | None,
        selector: str | None,
        resolved_url: str | None,
        submitted: bool = False,
        selected_result: str | None = None,
    ) -> IntentExecutionResult:
        depth = max(0, len(self.attempted_selectors) - 1) if self.attempted_selectors else 0
        return IntentExecutionResult(
            action=self.action,
            target=self.target,
            intent=intent,
            strategy=strategy,
            selector=selector,
            resolved_url=resolved_url,
            fallback_depth=depth,
            attempted_selectors=list(self.attempted_selectors),
            submitted=submitted,
            selected_result=selected_result,
        )

    async def _page_context(self) -> dict[str, Any]:
        return await self.runner.describe_current_page()

    def _matching_affordances(
        self,
        page_context: dict[str, Any],
        *,
        affordance_types: set[str],
        target: str,
        require_search_signal: bool = False,
    ) -> list[dict[str, Any]]:
        normalized_target = _normalized_text(target)
        if not normalized_target:
            return []

        candidates: list[tuple[float, dict[str, Any]]] = []
        for item in page_context.get("affordances", []) or []:
            affordance_type = _normalized_text(item.get("type"))
            if affordance_type not in affordance_types:
                continue

            signals = {str(value) for value in item.get("signals", []) or []}
            if require_search_signal and "search_keyword" not in signals:
                continue

            label = _normalized_text(item.get("label"))
            description = _normalized_text(item.get("description"))
            selector = _normalized_text(item.get("selector"))
            if not selector:
                continue

            score = _target_match_score(normalized_target, label)
            score = max(score, _target_match_score(normalized_target, description))
            if not score:
                continue
            score += float(item.get("confidence") or 0.0)
            candidates.append((score, item))

        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in candidates[:4]]

    async def _click_affordance(
        self,
        affordance: dict[str, Any],
        *,
        strategy_prefix: str,
    ) -> IntentExecutionResult:
        selector = _normalized_text(affordance.get("selector"))
        label = _normalized_text(affordance.get("label")) or self.target
        self._record_attempt(selector)
        outcome = await self.runner._click_locator_with_handoff(
            self.runner.page.locator(selector),
            target=label,
            selector=selector,
            strategy=strategy_prefix,
        )
        return self._result(
            intent="click",
            strategy=getattr(outcome, "strategy", strategy_prefix),
            selector=getattr(outcome, "selector", selector),
            resolved_url=getattr(outcome, "resolved_url", None),
        )


class OpenIntentExecutor(IntentExecutor):
    async def execute(self) -> IntentExecutionResult:
        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        trimmed = self.target.strip() or self.runner.site_url
        resolved_target = self.runner._resolve_url(trimmed)
        direct_target = _unwrap_known_redirect(resolved_target)
        fallback_url = _known_direct_url(self.runner.site_url, trimmed)

        if trimmed.startswith(("http://", "https://", "/")) or direct_target != resolved_target:
            self._record_attempt(direct_target)
            await self.runner._navigate_with_recovery(direct_target, action=f"opening {direct_target}")
            return self._result(
                intent="open",
                strategy="direct_url",
                selector=None,
                resolved_url=self.runner.page.url,
            )

        if fallback_url is not None:
            self._record_attempt(fallback_url)
            await self.runner._navigate_with_recovery(fallback_url, action=f"opening {fallback_url}")
            return self._result(
                intent="open",
                strategy="known_route_fallback",
                selector=None,
                resolved_url=self.runner.page.url,
            )

        if " " not in trimmed and not self.runner._is_explicit_locator(trimmed):
            self._record_attempt(resolved_target)
            await self.runner._navigate_with_recovery(resolved_target, action=f"opening {resolved_target}")
            return self._result(
                intent="open",
                strategy="relative_url",
                selector=None,
                resolved_url=self.runner.page.url,
            )

        click_result = await ClickIntentExecutor(
            self.runner,
            action=self.action,
            target=trimmed,
            text=self.text,
        ).execute()
        click_result.intent = "open"
        return click_result


class ClickIntentExecutor(IntentExecutor):
    async def execute(self) -> IntentExecutionResult:
        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        trimmed = self.target.strip()
        if not trimmed:
            raise ValueError("Click target is empty.")

        if trimmed.lower() == "first-link":
            self._record_attempt("first-link")
            outcome = await self.runner._open_first_internal_link()
            return self._result(
                intent="click",
                strategy=getattr(outcome, "strategy", "first_internal_link"),
                selector=getattr(outcome, "selector", None),
                resolved_url=getattr(outcome, "resolved_url", page.url),
            )

        if trimmed.startswith(("http://", "https://", "/")):
            resolved_url = _unwrap_known_redirect(self.runner._resolve_url(trimmed))
            self._record_attempt(resolved_url)
            await self.runner._navigate_with_recovery(resolved_url, action=f"opening {resolved_url}")
            return self._result(
                intent="click",
                strategy="direct_url",
                selector=None,
                resolved_url=self.runner.page.url,
            )

        if self.runner._is_explicit_locator(trimmed):
            self._record_attempt(trimmed)
            outcome = await self.runner._click_locator_with_handoff(
                page.locator(trimmed if not trimmed.startswith("text=") else f"text={trimmed[5:]}"),
                target=self.target,
                selector=trimmed,
                strategy="explicit_selector",
            )
            return self._result(
                intent="click",
                strategy=getattr(outcome, "strategy", "explicit_selector"),
                selector=getattr(outcome, "selector", trimmed),
                resolved_url=getattr(outcome, "resolved_url", page.url),
            )

        page_context = await self._page_context()
        for affordance in self._matching_affordances(
            page_context,
            affordance_types={"click", "result"},
            target=trimmed,
        ):
            try:
                return await self._click_affordance(
                    affordance,
                    strategy_prefix=f"affordance_{_normalized_text(affordance.get('source')) or 'match'}",
                )
            except Exception:  # noqa: BLE001
                continue

        candidates = [
            (page.get_by_role("button", name=trimmed), f'role=button[name="{trimmed}"]', "role_button"),
            (page.get_by_role("tab", name=trimmed), f'role=tab[name="{trimmed}"]', "role_tab"),
            (page.get_by_role("link", name=trimmed), f'role=link[name="{trimmed}"]', "role_link"),
        ]
        for locator, selector, strategy in candidates:
            if await locator.count():
                self._record_attempt(selector)
                outcome = await self.runner._click_locator_with_handoff(
                    locator,
                    target=self.target,
                    selector=selector,
                    strategy=strategy,
                )
                return self._result(
                    intent="click",
                    strategy=getattr(outcome, "strategy", strategy),
                    selector=getattr(outcome, "selector", selector),
                    resolved_url=getattr(outcome, "resolved_url", page.url),
                )

        self._record_attempt(f"fuzzy::{trimmed}")
        normalized_target = self.runner._normalize_click_label(trimmed)
        candidates = page.locator("button, [role='button'], [role='tab'], a[href], tp-yt-paper-button")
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
                if not self.runner._click_labels_match(normalized_target, label):
                    continue
                selector = f"button_like[{index}]"
                self._record_attempt(selector)
                outcome = await self.runner._click_locator_with_handoff(
                    candidate,
                    target=self.target,
                    selector=selector,
                    strategy="fuzzy_button_match",
                )
                return self._result(
                    intent="click",
                    strategy=getattr(outcome, "strategy", "fuzzy_button_match"),
                    selector=getattr(outcome, "selector", selector),
                    resolved_url=getattr(outcome, "resolved_url", page.url),
                )
            except Exception:  # noqa: BLE001
                continue

        fallback_url = _known_direct_url(self.runner.site_url, trimmed)
        if fallback_url is not None:
            self._record_attempt(fallback_url)
            await page.goto(fallback_url, wait_until="domcontentloaded")
            await self.runner._wait_for_page_ready()
            return self._result(
                intent="click",
                strategy="known_route_fallback",
                selector=None,
                resolved_url=page.url,
            )

        raise ValueError(f"Could not click target: {self.target}")


class TypeIntentExecutor(IntentExecutor):
    async def execute(self) -> IntentExecutionResult:
        if not self.target.strip():
            raise ValueError("Type target is empty.")
        if not self.text.strip():
            raise ValueError("Type text is empty.")

        page_context = await self._page_context()
        if _looks_like_search_target(self.target, self.text, page_context):
            return await SearchIntentExecutor(
                self.runner,
                action=self.action,
                target=self.target,
                text=self.text,
            ).execute()

        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        trimmed = self.target.strip()
        await self.runner._wait_for_page_ready()
        if self.runner._is_explicit_locator(trimmed):
            self._record_attempt(trimmed)
            locator = page.locator(trimmed if not trimmed.startswith("text=") else f"text={trimmed[5:]}")
            if await self.runner._fill_first_editable(locator, self.text):
                return self._result(
                    intent="type",
                    strategy="explicit_selector",
                    selector=trimmed,
                    resolved_url=page.url,
                )

        for affordance in self._matching_affordances(
            page_context,
            affordance_types={"input"},
            target=trimmed,
        ):
            selector = _normalized_text(affordance.get("selector"))
            self._record_attempt(selector)
            if await self.runner._fill_first_editable(page.locator(selector), self.text):
                return self._result(
                    intent="type",
                    strategy=f"affordance_{_normalized_text(affordance.get('source')) or 'input'}",
                    selector=selector,
                    resolved_url=page.url,
                )

        for input_item in page_context.get("inputs", []) or []:
            selector = _normalized_text(input_item.get("selector"))
            label = _normalized_text(input_item.get("label"))
            if not selector or not _target_match_score(_normalized_text(trimmed), label):
                continue
            self._record_attempt(selector)
            if await self.runner._fill_first_editable(page.locator(selector), self.text):
                return self._result(
                    intent="type",
                    strategy="page_context_input",
                    selector=selector,
                    resolved_url=page.url,
                )

        fallbacks = [
            ("input[type='email'], input[name*='email' i]", any(token in trimmed.lower() for token in {"email", "e-mail"}), "email_fallback"),
            ("input[type='password'], input[name*='password' i]", "password" in trimmed.lower(), "password_fallback"),
            ("input[type='text'], textarea", True, "generic_text_input"),
        ]
        for selector, enabled, strategy in fallbacks:
            if not enabled:
                continue
            self._record_attempt(selector)
            if await self.runner._fill_first_editable(page.locator(selector), self.text):
                return self._result(
                    intent="type",
                    strategy=strategy,
                    selector=selector,
                    resolved_url=page.url,
                )

        label_locator = page.get_by_label(trimmed)
        self._record_attempt(f"label::{trimmed}")
        if await self.runner._fill_first_editable(label_locator, self.text):
            return self._result(
                intent="type",
                strategy="label_match",
                selector=trimmed,
                resolved_url=page.url,
            )

        placeholder_locator = page.get_by_placeholder(trimmed)
        self._record_attempt(f"placeholder::{trimmed}")
        if await self.runner._fill_first_editable(placeholder_locator, self.text):
            return self._result(
                intent="type",
                strategy="placeholder_match",
                selector=trimmed,
                resolved_url=page.url,
            )

        raise ValueError(f"Could not type into target: {self.target}")


class SearchIntentExecutor(IntentExecutor):
    async def execute(self) -> IntentExecutionResult:
        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        await self.runner._wait_for_page_ready()
        page_context = await self._page_context()
        input_selector = await self._ensure_search_surface(page_context)
        self._record_attempt(input_selector)
        if not await self.runner._fill_first_editable(page.locator(input_selector), self.text):
            fallback_url = _known_direct_url(self.runner.site_url, self.text)
            if fallback_url is not None:
                self._record_attempt(fallback_url)
                await page.goto(fallback_url, wait_until="domcontentloaded")
                await self.runner._wait_for_page_ready()
                return self._result(
                    intent="search",
                    strategy="known_route_fallback",
                    selector=None,
                    resolved_url=page.url,
                )
            raise ValueError(f"Could not type into target: {self.target}")

        await page.wait_for_timeout(350)
        selected = await ResultSelectionExecutor(
            self.runner,
            action=self.action,
            target=self.target,
            text=self.text,
        ).execute_optional()
        if selected is not None:
            selected.intent = "search"
            selected.attempted_selectors = [*self.attempted_selectors, *selected.attempted_selectors]
            selected.fallback_depth = max(0, len(selected.attempted_selectors) - 1)
            return selected

        fallback_url = _known_direct_url(self.runner.site_url, self.text)
        if fallback_url is not None:
            self._record_attempt(fallback_url)
            await page.goto(fallback_url, wait_until="domcontentloaded")
            await self.runner._wait_for_page_ready()
            return self._result(
                intent="search",
                strategy="known_route_fallback",
                selector=input_selector,
                resolved_url=page.url,
            )

        submit = await SubmitIntentExecutor(
            self.runner,
            action=self.action,
            target=self.target,
            text=self.text,
        ).execute_optional()
        if submit is not None:
            submit.intent = "search"
            submit.attempted_selectors = [*self.attempted_selectors, *submit.attempted_selectors]
            submit.fallback_depth = max(0, len(submit.attempted_selectors) - 1)
            return submit

        self._record_attempt("keyboard:Enter")
        await page.keyboard.press("Enter")
        await self.runner._wait_for_page_ready()
        return self._result(
            intent="search",
            strategy="search_submit_enter",
            selector=input_selector,
            resolved_url=page.url,
            submitted=True,
        )

    async def _ensure_search_surface(self, page_context: dict[str, Any]) -> str:
        page = self.runner.page
        if page is None:
            raise RuntimeError("Runner page is unavailable.")

        preferred_inputs = self._matching_affordances(
            page_context,
            affordance_types={"input"},
            target=self.target or "search",
            require_search_signal=False,
        )
        for affordance in preferred_inputs:
            trigger_selector = _normalized_text(affordance.get("trigger_selector"))
            if trigger_selector:
                self._record_attempt(trigger_selector)
                await ClickIntentExecutor(
                    self.runner,
                    action="click",
                    target=trigger_selector,
                ).execute()
                page_context = await self._page_context()
            selector = _normalized_text(affordance.get("selector"))
            if not selector:
                continue
            locator = page.locator(selector)
            if await locator.count():
                return selector

        search_inputs = [
            item
            for item in page_context.get("affordances", []) or []
            if _normalized_text(item.get("type")) == "input"
            and "search_keyword" in {str(value) for value in item.get("signals", []) or []}
        ]
        for affordance in search_inputs:
            trigger_selector = _normalized_text(affordance.get("trigger_selector"))
            if trigger_selector:
                self._record_attempt(trigger_selector)
                await ClickIntentExecutor(
                    self.runner,
                    action="click",
                    target=trigger_selector,
                ).execute()
                page_context = await self._page_context()
                break
            selector = _normalized_text(affordance.get("selector"))
            if selector:
                return selector

        refreshed_inputs = [
            item
            for item in page_context.get("affordances", []) or []
            if _normalized_text(item.get("type")) == "input"
            and "search_keyword" in {str(value) for value in item.get("signals", []) or []}
        ]
        for affordance in refreshed_inputs:
            selector = _normalized_text(affordance.get("selector"))
            if selector:
                return selector

        triggers = [
            item
            for item in page_context.get("affordances", []) or []
            if _normalized_text(item.get("type")) == "click"
            and "search_keyword" in {str(value) for value in item.get("signals", []) or []}
        ]
        for affordance in triggers[:2]:
            selector = _normalized_text(affordance.get("selector"))
            if not selector:
                continue
            self._record_attempt(selector)
            await ClickIntentExecutor(
                self.runner,
                action="click",
                target=selector,
            ).execute()
            refreshed = await self._page_context()
            for item in refreshed.get("affordances", []) or []:
                signals = {str(value) for value in item.get("signals", []) or []}
                if _normalized_text(item.get("type")) == "input" and "search_keyword" in signals:
                    selector = _normalized_text(item.get("selector"))
                    if selector:
                        return selector

        for selector in GENERIC_SEARCH_SELECTORS:
            self._record_attempt(selector)
            locator = page.locator(selector)
            if await locator.count():
                return selector

        raise ValueError(f"Could not type into target: {self.target}")


class ResultSelectionExecutor(IntentExecutor):
    async def execute_optional(self) -> IntentExecutionResult | None:
        page = self.runner.page
        if page is None:
            return None

        page_context = await self._page_context()
        query = _normalized_text(self.text)
        affordance_candidates: list[tuple[float, dict[str, Any]]] = []
        for item in page_context.get("affordances", []) or []:
            if _normalized_text(item.get("type")) != "result":
                continue
            score = _query_match_score(query, _normalized_text(item.get("label")))
            affordance_candidates.append((score + float(item.get("confidence") or 0.0), item))
        affordance_candidates.sort(key=lambda pair: pair[0], reverse=True)
        for _, affordance in affordance_candidates[:3]:
            selector = _normalized_text(affordance.get("selector"))
            if not selector:
                continue
            self._record_attempt(selector)
            try:
                outcome = await self.runner._click_locator_with_handoff(
                    page.locator(selector),
                    target=self.text,
                    selector=selector,
                    strategy="autocomplete_result",
                )
                return self._result(
                    intent="select_result",
                    strategy=getattr(outcome, "strategy", "autocomplete_result"),
                    selector=getattr(outcome, "selector", selector),
                    resolved_url=getattr(outcome, "resolved_url", page.url),
                    selected_result=_normalized_text(affordance.get("label")),
                )
            except Exception:  # noqa: BLE001
                continue

        for selector in AUTOCOMPLETE_SELECTORS:
            locator = page.locator(selector)
            count = min(await locator.count(), 12)
            best_index: int | None = None
            best_score = 0.0
            best_label = ""
            for index in range(count):
                candidate = locator.nth(index)
                try:
                    if not await candidate.is_visible():
                        continue
                    label = " ".join((await candidate.inner_text()).split())
                    score = _query_match_score(query, label)
                    if score > best_score:
                        best_score = score
                        best_index = index
                        best_label = label
                except Exception:  # noqa: BLE001
                    continue

            if best_index is None or best_score <= 0:
                continue

            selected_locator = locator.nth(best_index)
            attempt_selector = f"{selector}[{best_index}]"
            self._record_attempt(attempt_selector)
            try:
                outcome = await self.runner._click_locator_with_handoff(
                    selected_locator,
                    target=self.text,
                    selector=attempt_selector,
                    strategy="autocomplete_result",
                )
                return self._result(
                    intent="select_result",
                    strategy=getattr(outcome, "strategy", "autocomplete_result"),
                    selector=getattr(outcome, "selector", attempt_selector),
                    resolved_url=getattr(outcome, "resolved_url", page.url),
                    selected_result=best_label,
                )
            except Exception:  # noqa: BLE001
                continue

        return None


class SubmitIntentExecutor(IntentExecutor):
    async def execute_optional(self) -> IntentExecutionResult | None:
        page = self.runner.page
        if page is None:
            return None

        for selector in SUBMIT_SELECTORS:
            locator = page.locator(selector)
            if await locator.count() == 0:
                continue
            self._record_attempt(selector)
            try:
                outcome = await self.runner._click_locator_with_handoff(
                    locator,
                    target=self.target or "submit",
                    selector=selector,
                    strategy="submit_button",
                )
                return self._result(
                    intent="submit",
                    strategy=getattr(outcome, "strategy", "submit_button"),
                    selector=getattr(outcome, "selector", selector),
                    resolved_url=getattr(outcome, "resolved_url", page.url),
                    submitted=True,
                )
            except Exception:  # noqa: BLE001
                continue

        return None


class IntentExecutorFactory:
    @staticmethod
    def create(
        runner: RunnerExecutorContext,
        *,
        action: str,
        target: str,
        text: str = "",
    ) -> IntentExecutor:
        normalized_action = action.strip().lower()
        if normalized_action == "open":
            return OpenIntentExecutor(runner, action=action, target=target, text=text)
        if normalized_action == "click":
            return ClickIntentExecutor(runner, action=action, target=target, text=text)
        if normalized_action == "type":
            return TypeIntentExecutor(runner, action=action, target=target, text=text)
        raise ValueError(f"Unsupported intent action: {action}")


def _normalized_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _normalized_tokens(value: str) -> set[str]:
    return {token for token in re.split(r"[^a-z0-9]+", value.lower()) if token}


def _target_match_score(target: str, label: str) -> float:
    normalized_target = target.lower()
    normalized_label = label.lower()
    if not normalized_target or not normalized_label:
        return 0.0
    if normalized_target == normalized_label:
        return 4.0
    if normalized_target in normalized_label or normalized_label in normalized_target:
        return 3.0
    target_tokens = _normalized_tokens(normalized_target)
    label_tokens = _normalized_tokens(normalized_label)
    if not target_tokens or not label_tokens:
        return 0.0
    overlap = len(target_tokens & label_tokens)
    if overlap == 0:
        return 0.0
    return 1.0 + (overlap / max(len(target_tokens), len(label_tokens)))


def _query_match_score(query: str, label: str) -> float:
    normalized_query = query.lower()
    normalized_label = label.lower()
    if not normalized_query or not normalized_label:
        return 0.0
    if normalized_query == normalized_label:
        return 5.0
    if normalized_query in normalized_label:
        return 4.0
    if normalized_query.startswith("0x") and normalized_query[:12] in normalized_label:
        return 3.5
    return _target_match_score(normalized_query, normalized_label)


def _looks_like_search_target(target: str, text: str, page_context: dict[str, Any]) -> bool:
    combined = f"{target} {text}".lower()
    if any(keyword in combined for keyword in SEARCH_KEYWORDS):
        return True
    for item in page_context.get("affordances", []) or []:
        signals = {str(value) for value in item.get("signals", []) or []}
        if "search_keyword" not in signals:
            continue
        label = _normalized_text(item.get("label")).lower()
        if _target_match_score(_normalized_text(target).lower(), label):
            return True
    return False


def _unwrap_known_redirect(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc in {"www.youtube.com", "youtube.com", "m.youtube.com"} and parsed.path == "/redirect":
        candidate = parse_qs(parsed.query).get("q")
        if candidate:
            return candidate[0]
    return url


def _known_direct_url(site_url: str, value: str) -> str | None:
    site_host = urlparse(site_url).netloc.lower()
    match = ADDRESS_PATTERN.search(value)
    if match and site_host.endswith("suiscan.xyz"):
        return urljoin("https://suiscan.xyz/", f"mainnet/account/{match.group(0)}")
    return None
