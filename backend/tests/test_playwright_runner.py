from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from backend.agents.browser_agent import AgentDecision, BrowserAgentConfig
from backend.browser.playwright_runner import (
    LOW_IMPACT_PAGE_READY_CHECK_SCRIPT,
    OperatorChokepoint,
    PAGE_READY_CHECK_SCRIPT,
    ActionResolution,
    BrowserPlanStep,
    BrowserRunCallbacks,
    PlaywrightPlanRunner,
)
from backend.browser.recovery_engine import StructuredRecoveryOutcome


class _FakeMouse:
    def __init__(self, events: list[object], error: Exception | None = None) -> None:
        self._events = events
        self._error = error

    async def wheel(self, x_pos: int, y_pos: int) -> None:
        self._events.append(("wheel", x_pos, y_pos))
        if self._error is not None:
            raise self._error


class _FakeKeyboard:
    def __init__(self, events: list[object]) -> None:
        self._events = events

    async def press(self, key: str) -> None:
        self._events.append(("press", key))


class _FakePage:
    def __init__(
        self,
        *,
        events: list[object] | None = None,
        wait_for_function_error: Exception | None = None,
        load_state_errors: dict[str, Exception] | None = None,
        goto_error: Exception | None = None,
        mouse_error: Exception | None = None,
        url: str = "https://example.com",
        title_text: str = "Example",
        body_text: str = "Example page content that is long enough to satisfy readiness checks.",
        focused: bool = False,
        visible: bool = True,
    ) -> None:
        self.events = events if events is not None else []
        self._wait_for_function_error = wait_for_function_error
        self._load_state_errors = dict(load_state_errors or {})
        self._goto_error = goto_error
        self.mouse = _FakeMouse(self.events, error=mouse_error)
        self.keyboard = _FakeKeyboard(self.events)
        self.url = url
        self._title_text = title_text
        self._body_text = body_text
        self._focused = focused
        self._visible = visible
        self._closed = False
        self.bring_to_front_calls = 0

    def is_closed(self) -> bool:
        return self._closed

    async def wait_for_load_state(self, state: str, timeout: int | None = None) -> None:
        self.events.append(("load_state", state, timeout))
        error = self._load_state_errors.pop(state, None)
        if error is not None:
            raise error

    async def wait_for_function(self, script: str, timeout: int | None = None) -> None:
        self.events.append(("wait_for_function", script, timeout))
        if self._wait_for_function_error is not None:
            raise self._wait_for_function_error

    async def wait_for_timeout(self, duration_ms: int) -> None:
        self.events.append(("timeout", duration_ms))

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        self.events.append(("goto", url, wait_until))
        if self._goto_error is not None:
            error = self._goto_error
            self._goto_error = None
            raise error
        self.url = url

    async def title(self) -> str:
        return self._title_text

    async def evaluate(self, script: str):
        self.events.append(("evaluate", script))
        if "document.hasFocus()" in script and "document.visibilityState" in script:
            return {
                "focused": self._focused,
                "visibilityState": "visible" if self._visible else "hidden",
            }
        return None

    def locator(self, selector: str):
        return _FakeLocator(self, selector)

    async def bring_to_front(self) -> None:
        self.bring_to_front_calls += 1
        self._focused = True

    async def close(self) -> None:
        self.events.append(("close",))
        self._closed = True


class _FakeLocator:
    def __init__(self, page: _FakePage, selector: str) -> None:
        self._page = page
        self._selector = selector

    async def text_content(self) -> str:
        self._page.events.append(("text_content", self._selector))
        return self._page._body_text

    async def inner_text(self) -> str:
        self._page.events.append(("inner_text", self._selector))
        return self._page._body_text


class _FakeContext:
    def __init__(self, replacement_page: _FakePage, *, pages: list[_FakePage] | None = None) -> None:
        self.replacement_page = replacement_page
        self.pages = list(pages or [])
        self.created_pages = 0
        self.route_patterns: list[str] = []

    async def new_page(self) -> _FakePage:
        self.created_pages += 1
        self.pages.append(self.replacement_page)
        return self.replacement_page

    async def route(self, pattern: str, handler) -> None:
        self.route_patterns.append(pattern)


class _FakeBrowser:
    def __init__(self, context: _FakeContext) -> None:
        self.contexts = [context]


class _FakeChromium:
    def __init__(self, browser: _FakeBrowser) -> None:
        self._browser = browser
        self.connected_urls: list[str] = []

    async def connect_over_cdp(self, url: str) -> _FakeBrowser:
        self.connected_urls.append(url)
        return self._browser


class _FakePlaywrightHandle:
    def __init__(self, browser: _FakeBrowser) -> None:
        self.chromium = _FakeChromium(browser)
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakePlaywrightLauncher:
    def __init__(self, handle: _FakePlaywrightHandle) -> None:
        self._handle = handle

    async def start(self) -> _FakePlaywrightHandle:
        return self._handle


class _FakeRequest:
    def __init__(self, *, url: str, resource_type: str) -> None:
        self.url = url
        self.resource_type = resource_type


class _FakeRoute:
    def __init__(self, request: _FakeRequest) -> None:
        self.request = request
        self.actions: list[str] = []

    async def abort(self) -> None:
        self.actions.append("abort")

    async def continue_(self) -> None:
        self.actions.append("continue")


class _FakeAgent:
    def __init__(self, decisions: list[AgentDecision]) -> None:
        self._decisions = decisions
        self.calls = 0

    def decide_next_action(self, **kwargs) -> AgentDecision:
        decision = self._decisions[self.calls]
        self.calls += 1
        return decision


class _RecoveryTrackingRunner(PlaywrightPlanRunner):
    def __init__(self) -> None:
        super().__init__(site_url="https://example.com", screenshot_interval_seconds=0)
        self.page = _FakePage()
        self._executed: list[AgentDecision] = []

    async def _wait_for_page_ready(self) -> None:
        return None

    async def describe_current_page(self) -> dict[str, object]:
        return {
            "url": "https://example.com",
            "title": "Example",
            "headings": [],
            "buttons": ["Continue"],
            "links": [],
            "inputs": [],
            "body_preview": "Example page",
        }

    async def _execute_agent_action(self, *, decision: AgentDecision, callbacks) -> ActionResolution:
        self._executed.append(decision)
        if len(self._executed) == 1:
            raise ValueError("first action failed")
        return ActionResolution(action=decision.action, target=decision.target, strategy="test-double")


class _StopConditionTrackingRunner(PlaywrightPlanRunner):
    def __init__(self) -> None:
        super().__init__(site_url="https://www.youtube.com/watch?v=jfKfPfyJRdk", screenshot_interval_seconds=0)
        self.page = _FakePage(url=self.site_url)

    async def _wait_for_page_ready(self) -> None:
        return None

    async def describe_current_page(self) -> dict[str, object]:
        return {
            "url": self.page.url,
            "title": "Example",
            "headings": [],
            "buttons": [],
            "links": [],
            "inputs": [],
            "body_preview": "Example page",
        }

    async def _execute_agent_action(self, *, decision: AgentDecision, callbacks) -> ActionResolution:
        if decision.target.startswith(("http://", "https://")):
            self.page.url = decision.target
        return ActionResolution(
            action=decision.action,
            target=decision.target,
            strategy="direct_url",
            resolved_url=self.page.url,
        )


class _InitialCrashRecoveryRunner(PlaywrightPlanRunner):
    def __init__(self) -> None:
        super().__init__(site_url="https://www.youtube.com/watch?v=jfKfPfyJRdk", screenshot_interval_seconds=0)
        events: list[object] = []
        self.page = _FakePage(
            events=events,
            url=self.site_url,
            wait_for_function_error=RuntimeError("Page.wait_for_function: Target crashed"),
        )
        self.replacement_page = _FakePage(events=events, url=self.site_url)
        self.context = _FakeContext(self.replacement_page)  # type: ignore[assignment]
        self.events = events

    async def describe_current_page(self) -> dict[str, object]:
        return {
            "url": self.page.url,
            "title": "Example",
            "headings": [],
            "buttons": [],
            "links": [],
            "inputs": [],
            "body_preview": "Example page content that is long enough to satisfy readiness checks.",
        }


class _PlanCompletionTrackingRunner(PlaywrightPlanRunner):
    def __init__(self) -> None:
        super().__init__(site_url="https://example.com", screenshot_interval_seconds=0)
        self.page = _FakePage(url=self.site_url)

    async def _wait_for_page_ready(self) -> None:
        return None

    async def _execute_step(self, *, step: BrowserPlanStep, callbacks) -> None:
        if step.target.startswith(("http://", "https://")):
            self.page.url = step.target

    async def evaluate_completion(
        self,
        *,
        goal: str,
        stop_condition: str,
        action: str = "",
        target: str = "",
    ):
        matched = action == "observe"
        return type("Evaluation", (), {
            "matched": matched,
            "status": "matched" if matched else "not_matched",
            "reason": "page_state_token_match" if matched else "condition_not_met",
        })()


class _IntentFallbackTrackingRunner(PlaywrightPlanRunner):
    def __init__(self, *, site_url: str) -> None:
        super().__init__(site_url=site_url, screenshot_interval_seconds=0)
        self.page = _FakePage(url=site_url)

    async def _wait_for_page_ready(self) -> None:
        return None

    async def describe_current_page(self) -> dict[str, object]:
        return {
            "url": self.page.url,
            "title": "Example",
            "headings": [],
            "buttons": [],
            "links": [],
            "inputs": [],
            "affordances": [],
            "overlay_states": [],
            "body_preview": "Example page",
        }


class _CallbackRecorder:
    def __init__(self) -> None:
        self.started: list[tuple[int, BrowserPlanStep]] = []
        self.completed: list[tuple[int, BrowserPlanStep]] = []
        self.failed: list[tuple[int, BrowserPlanStep, Exception]] = []
        self.logs: list[tuple[str, str, dict[str, object] | None]] = []
        self.recovery_requests: list[tuple[AgentDecision, Exception]] = []
        self.capture_calls = 0
        self.recovery_outcome = StructuredRecoveryOutcome(
            recovered=False,
            escalated=False,
            failure_mode="unknown",
            failure_category="action_failed",
            playbook="generic",
            reason="No recovery configured in this test.",
        )

    def build(self) -> BrowserRunCallbacks:
        return BrowserRunCallbacks(
            on_step_started=self.on_step_started,
            on_step_completed=self.on_step_completed,
            on_step_failed=self.on_step_failed,
            on_recovery=self.on_recovery,
            on_log=self.on_log,
            on_capture_frame=self.on_capture_frame,
            on_wait_for_resume=self.on_wait_for_resume,
            on_observe_window=self.on_observe_window,
        )

    async def on_step_started(self, index: int, step: BrowserPlanStep) -> None:
        self.started.append((index, step))

    async def on_step_completed(self, index: int, step: BrowserPlanStep) -> None:
        self.completed.append((index, step))

    async def on_step_failed(self, index: int, step: BrowserPlanStep, exc: Exception) -> None:
        self.failed.append((index, step, exc))

    async def on_log(self, level: str, message: str, metadata: dict[str, object] | None = None) -> None:
        self.logs.append((level, message, metadata))

    async def on_recovery(self, decision: AgentDecision, exc: Exception) -> StructuredRecoveryOutcome:
        self.recovery_requests.append((decision, exc))
        return self.recovery_outcome

    async def on_capture_frame(self) -> None:
        self.capture_calls += 1
        return None

    async def on_wait_for_resume(self) -> None:
        return None

    async def on_observe_window(self) -> None:
        return None


class _ReadyTrackingRunner(PlaywrightPlanRunner):
    def __init__(self, *, events: list[object]) -> None:
        super().__init__(site_url="https://example.com")
        self._events = events

    async def _wait_for_page_ready(self) -> None:
        self._events.append("wait")


class _OverlayPreflightRunner(PlaywrightPlanRunner):
    def __init__(self) -> None:
        super().__init__(site_url="https://example.com", screenshot_interval_seconds=0)
        self.page = _FakePage()
        self.dismissed = False
        self.dismiss_targets: list[str] = []

    async def _wait_for_page_ready(self) -> None:
        return None

    async def describe_current_page(self) -> dict[str, object]:
        if self.dismissed:
            return {
                "url": "https://example.com",
                "title": "Example",
                "buttons": [],
                "links": [],
                "inputs": [],
                "overlay_states": [],
                "active_overlays": [],
                "affordances": [],
                "snapshot": {
                    "count": 0,
                    "lines": [],
                    "targets": [],
                },
                "snapshot_lines": [],
                "body_preview": "Example page",
            }
        return {
            "url": "https://example.com",
            "title": "Example",
            "buttons": [],
            "links": [],
            "inputs": [],
            "overlay_states": [],
            "active_overlays": [
                {
                    "selector": "aside.messages-drawer",
                    "role": "complementary",
                    "label": "Messages",
                }
            ],
            "affordances": [
                {
                    "type": "click",
                    "label": "Close messages",
                    "selector": "button[aria-label='Close messages']",
                    "signals": ["overlay_child"],
                    "confidence": 0.98,
                    "role": "button",
                    "description": "Clickable control in Messages",
                }
            ],
            "snapshot": {
                "count": 2,
                "lines": [
                    '31: click "Continue"',
                    '32: click "Close messages drawer overlay"',
                ],
                "targets": [
                    {
                        "ref": 31,
                        "category": "candidate",
                        "kind": "click",
                        "label": "Continue",
                        "selector": "button.continue",
                        "description": "Clickable control",
                        "role": "button",
                        "signals": [],
                    },
                    {
                        "ref": 32,
                        "category": "candidate",
                        "kind": "click",
                        "label": "Close messages drawer overlay",
                        "selector": "button[aria-label='Close messages']",
                        "description": "Clickable control in Messages",
                        "role": "button",
                        "signals": ["overlay_child"],
                    },
                ],
            },
            "snapshot_lines": [
                '31: click "Continue"',
                '32: click "Close messages drawer overlay"',
            ],
            "body_preview": "Example page",
        }

    async def _click_target(self, target: str) -> ActionResolution:
        self.dismiss_targets.append(target)
        self.dismissed = True
        return ActionResolution(action="click", target=target, strategy="test-overlay-dismiss")

    async def _scan_affordance_payload(self) -> dict[str, object]:
        if self.dismissed:
            return {"candidates": [], "overlays": []}
        return {
            "candidates": [],
            "overlays": [
                {
                    "selector": "aside.messages-drawer",
                    "role": "complementary",
                    "label": "Messages",
                }
            ],
        }


class _AgentOverlayPreflightRunner(_OverlayPreflightRunner):
    def __init__(self) -> None:
        super().__init__()
        self.executed: list[AgentDecision] = []

    async def _execute_agent_action(self, *, decision: AgentDecision, callbacks) -> ActionResolution:
        self.executed.append(decision)
        if not self.dismissed:
            raise ValueError("overlay still present")
        return ActionResolution(action=decision.action, target=decision.target, strategy="overlay-preflight-test")

    async def evaluate_completion(
        self,
        *,
        goal: str,
        stop_condition: str,
        action: str = "",
        target: str = "",
    ):
        matched = action == "click" and target == "Continue"
        return type("Evaluation", (), {
            "matched": matched,
            "status": "matched" if matched else "not_matched",
            "reason": "page_state_token_match" if matched else "condition_not_met",
        })()


class _QuietRequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return None


class _LocalHtmlSite:
    def __init__(self, pages: dict[str, str]) -> None:
        self._pages = pages
        self._tempdir = tempfile.TemporaryDirectory()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    def start(self) -> str:
        from pathlib import Path

        root = Path(self._tempdir.name)
        for relative_path, contents in self._pages.items():
            path = root / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="utf-8")

        handler = partial(_QuietRequestHandler, directory=self._tempdir.name)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}/"
        return self.url

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._tempdir.cleanup()


class PlaywrightPlanRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_low_impact_media_site_detection_matches_youtube_watch_urls(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://www.youtube.com/watch?v=jfKfPfyJRdk")

        self.assertTrue(runner._is_low_impact_media_site())
        self.assertTrue(runner._is_low_impact_media_site("https://youtu.be/jfKfPfyJRdk"))
        self.assertFalse(runner._is_low_impact_media_site("https://example.com/docs"))

    async def test_browser_channel_defaults_to_real_chromium_headless(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")

        self.assertEqual(runner.browser_channel, "chromium")

    async def test_browser_channel_accepts_default_sentinel_to_disable_channel_override(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com", browser_channel="default")

        self.assertIsNone(runner.browser_channel)

    async def test_attached_mode_reuses_existing_user_page_instead_of_opening_new_tab(self) -> None:
        internal_page = _FakePage(url="chrome-extension://abc/popup.html", focused=True)
        user_page = _FakePage(url="https://example.com/dashboard", focused=True)
        replacement_page = _FakePage(url="about:blank")
        context = _FakeContext(replacement_page, pages=[internal_page, user_page])
        browser = _FakeBrowser(context)
        playwright = _FakePlaywrightHandle(browser)

        with patch("backend.browser.playwright_runner.async_playwright", return_value=_FakePlaywrightLauncher(playwright)):
            runner = PlaywrightPlanRunner(
                site_url="https://example.com",
                screenshot_interval_seconds=0,
                profile_mode="attached",
                cdp_url="http://127.0.0.1:9222",
            )
            await runner.start()
            try:
                self.assertIs(runner.page, user_page)
                self.assertFalse(runner._owns_page)
                self.assertEqual(context.created_pages, 0)
                self.assertEqual(context.route_patterns, ["**/*"])
                self.assertEqual(playwright.chromium.connected_urls, ["http://127.0.0.1:9222"])
            finally:
                await runner.stop()

        self.assertTrue(playwright.stopped)

    async def test_attached_mode_crash_recovery_avoids_reusing_the_same_page(self) -> None:
        crashed_page = _FakePage(url="https://example.com/crashed", focused=True)
        replacement_page = _FakePage(url="https://example.com/recovered", focused=True)
        context = _FakeContext(replacement_page, pages=[crashed_page])
        runner = PlaywrightPlanRunner(
            site_url="https://example.com",
            screenshot_interval_seconds=0,
            profile_mode="attached",
            cdp_url="http://127.0.0.1:9222",
        )
        runner.context = context  # type: ignore[assignment]
        runner.page = crashed_page  # type: ignore[assignment]
        runner._owns_page = False

        await runner._recreate_page_after_crash()

        self.assertIs(runner.page, replacement_page)
        self.assertTrue(runner._owns_page)
        self.assertEqual(context.created_pages, 1)
        self.assertEqual(crashed_page.bring_to_front_calls, 0)

    async def test_route_nonessential_request_aborts_images_for_low_impact_media_sites(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://www.youtube.com/watch?v=jfKfPfyJRdk")
        route = _FakeRoute(
            _FakeRequest(
                url="https://i.ytimg.com/vi/jfKfPfyJRdk/hqdefault.jpg",
                resource_type="image",
            )
        )

        await runner._route_nonessential_request(route)

        self.assertEqual(route.actions, ["abort"])

    async def test_click_label_match_normalizes_show_more_to_more(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")

        self.assertTrue(runner._click_labels_match("show more", "...more"))
        self.assertFalse(runner._click_labels_match("show more", "More actions"))

    async def test_click_label_match_allows_descriptive_target_to_match_shorter_visible_label(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")

        self.assertTrue(runner._click_labels_match("the spotify list", "Spotify"))

    async def test_explicit_locator_detection_ignores_raw_more_label(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")

        self.assertFalse(runner._is_explicit_locator("...more"))
        self.assertTrue(runner._is_explicit_locator(".button"))
        self.assertTrue(runner._is_explicit_locator("css=.button"))

    async def test_wait_for_page_ready_uses_rendered_text_gate(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")
        page = _FakePage()
        runner.page = page

        await runner._wait_for_page_ready()

        self.assertIn(("load_state", "domcontentloaded", None), page.events)
        self.assertIn(("load_state", "load", 5_000), page.events)
        self.assertIn(("wait_for_function", PAGE_READY_CHECK_SCRIPT, 4_500), page.events)
        self.assertIn("document.body.innerText", PAGE_READY_CHECK_SCRIPT)
        self.assertNotIn("textContent", PAGE_READY_CHECK_SCRIPT)
        self.assertEqual(page.events[-1], ("timeout", 120))

    async def test_wait_for_page_ready_falls_back_after_timeout(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")
        page = _FakePage(wait_for_function_error=PlaywrightTimeoutError("timed out"))
        runner.page = page

        await runner._wait_for_page_ready()

        self.assertIn(("timeout", 600), page.events)
        self.assertEqual(page.events[-1], ("timeout", 120))

    async def test_wait_for_page_ready_uses_low_impact_short_path(self) -> None:
        site_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk"
        runner = PlaywrightPlanRunner(site_url=site_url)
        page = _FakePage(url=site_url)
        runner.page = page

        await runner._wait_for_page_ready()

        self.assertIn(("load_state", "domcontentloaded", None), page.events)
        self.assertIn(("wait_for_function", LOW_IMPACT_PAGE_READY_CHECK_SCRIPT, 900), page.events)
        self.assertNotIn(("load_state", "load", 5_000), page.events)
        self.assertEqual(page.events[-1], ("timeout", 30))

    async def test_wait_for_page_ready_reuses_recent_standard_page_state(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com")
        page = _FakePage()
        runner.page = page

        await runner._wait_for_page_ready()
        first_events = list(page.events)

        await runner._wait_for_page_ready()

        self.assertEqual(page.events, first_events)

    async def test_wait_for_page_ready_reuses_recent_low_impact_state(self) -> None:
        site_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk"
        runner = PlaywrightPlanRunner(site_url=site_url)
        page = _FakePage(url=site_url)
        runner.page = page

        await runner._wait_for_page_ready()
        first_events = list(page.events)

        await runner._wait_for_page_ready()

        self.assertEqual(page.events, first_events)

    async def test_detect_operator_chokepoint_flags_datadome_page_signals(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://www.etsy.com")

        chokepoint = runner._detect_operator_chokepoint_from_signals(
            url="https://www.etsy.com/",
            title="Etsy",
            body_text=(
                "Access is temporarily restricted. "
                "We detected unusual activity from your device or network. "
                "Automated (bot) activity on your network."
            ),
        )

        self.assertIsNotNone(chokepoint)
        self.assertEqual(chokepoint, OperatorChokepoint(
            kind="datadome",
            summary="Blocked by an anti-bot challenge page. Handing off to the operator.",
            source="body",
        ))

    async def test_follow_up_preflight_dismisses_unrelated_active_overlay(self) -> None:
        runner = _OverlayPreflightRunner()
        callbacks = _CallbackRecorder()

        await runner._prepare_follow_up_page_state(
            goal="Click on the activity tab",
            stop_condition="Stop when the activity tab is open.",
            callbacks=callbacks.build(),
        )

        self.assertEqual(runner.dismiss_targets, ["button[aria-label='Close messages']"])
        self.assertNotIn(("press", "Escape"), runner.page.events)
        self.assertIn(("timeout", 180), runner.page.events)
        self.assertTrue(
            any(
                metadata is not None
                and metadata.get("event") == "overlay"
                and metadata.get("source") == "follow_up_preflight"
                for _, _, metadata in callbacks.logs
            )
        )

    async def test_agent_page_context_suppresses_recently_dismissed_overlay_refs(self) -> None:
        runner = _OverlayPreflightRunner()
        before_context = await runner.describe_current_page()
        runner._remember_dismissed_overlay_targets(
            page_context=before_context,
            dismiss_target="button[aria-label='Close messages']",
        )

        filtered_context = await runner._describe_page_context_for_agent()

        self.assertTrue(
            all(item.get("label") != "Close messages" for item in filtered_context["affordances"])
        )
        self.assertEqual(filtered_context["snapshot_lines"], ['31: click "Continue"'])
        self.assertTrue(
            all(
                str(item.get("label")) != "Close messages drawer overlay"
                for item in filtered_context["snapshot"]["targets"]
            )
        )

    async def test_run_agent_auto_dismisses_messages_overlay_before_next_decision(self) -> None:
        runner = _AgentOverlayPreflightRunner()
        agent = _FakeAgent(
            [
                AgentDecision(action="click", target="Continue", reason="Continue to the next step."),
            ]
        )
        callbacks = _CallbackRecorder()

        completed_steps = await runner.run_agent(
            goal="Launch Applicant Questionnaire",
            stop_condition="Stop when the next page is visible.",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=2,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 1)
        self.assertEqual(runner.dismiss_targets, ["button[aria-label='Close messages']"])
        self.assertEqual(len(callbacks.recovery_requests), 0)
        self.assertTrue(
            any(
                metadata is not None
                and metadata.get("event") == "overlay"
                and metadata.get("source") == "agent_preflight"
                for _, _, metadata in callbacks.logs
            )
        )

    async def test_frame_loop_skips_preview_when_page_lock_is_busy(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com", screenshot_interval_seconds=0.01)
        runner.page = _FakePage()
        callbacks = _CallbackRecorder()
        page_lock = asyncio.Lock()

        await page_lock.acquire()
        try:
            await runner._start_frame_loop(page_lock=page_lock, callbacks=callbacks.build())
            await asyncio.sleep(0.05)
        finally:
            await runner._stop_frame_loop()
            page_lock.release()

        self.assertEqual(callbacks.capture_calls, 0)

    async def test_body_text_uses_text_content_for_low_impact_sites(self) -> None:
        site_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk"
        runner = PlaywrightPlanRunner(site_url=site_url)
        page = _FakePage(url=site_url, body_text="  lofi   girl  live  ")
        runner.page = page

        body_text = await runner._body_text()

        self.assertEqual(body_text, "lofi girl live")
        self.assertIn(("text_content", "body"), page.events)
        self.assertNotIn(("inner_text", "body"), page.events)

    async def test_scroll_page_waits_for_ready_before_wheel(self) -> None:
        events: list[object] = []
        runner = _ReadyTrackingRunner(events=events)
        runner.page = _FakePage(events=events)

        await runner._scroll_page(900)

        self.assertEqual(events[:2], ["wait", ("wheel", 0, 900)])

    async def test_scroll_page_rewrites_target_crash(self) -> None:
        runner = _ReadyTrackingRunner(events=[])
        runner.page = _FakePage(mouse_error=RuntimeError("Mouse.wheel: Target crashed"))

        with self.assertRaisesRegex(RuntimeError, "browser page crashed while scrolling"):
            await runner._scroll_page(900)

    async def test_run_agent_recovers_after_single_failed_action(self) -> None:
        runner = _RecoveryTrackingRunner()
        agent = _FakeAgent(
            [
                AgentDecision(action="click", target="Continue", reason="Try the primary CTA."),
                AgentDecision(action="finish", reason="The mission is complete."),
            ]
        )
        callbacks = _CallbackRecorder()

        completed_steps = await runner.run_agent(
            goal="Complete the mission",
            stop_condition="Done",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=3,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 0)
        self.assertEqual(len(callbacks.failed), 1)
        self.assertEqual(len(callbacks.completed), 0)
        self.assertEqual(len(callbacks.recovery_requests), 1)
        self.assertTrue(
            any(
                "structured recovery could not resolve it" in message
                for level, message, _ in callbacks.logs
                if level == "warning"
            )
        )

    async def test_run_agent_continues_after_structured_recovery_applies(self) -> None:
        runner = _RecoveryTrackingRunner()
        agent = _FakeAgent(
            [
                AgentDecision(action="click", target="Continue", reason="Try the primary CTA."),
                AgentDecision(action="finish", reason="The mission is complete."),
            ]
        )
        callbacks = _CallbackRecorder()
        callbacks.recovery_outcome = StructuredRecoveryOutcome(
            recovered=True,
            escalated=False,
            failure_mode="affordance_miss",
            failure_category="affordance_miss",
            playbook="generic",
            strategy="retry_original_action",
            reason="Retry after a small state change.",
        )

        completed_steps = await runner.run_agent(
            goal="Complete the mission",
            stop_condition="Done",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=3,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 0)
        self.assertEqual(len(callbacks.recovery_requests), 1)
        self.assertTrue(
            any(
                "Structured recovery updated the page state" in message
                for level, message, _ in callbacks.logs
                if level == "info"
            )
        )

    async def test_run_agent_retries_original_action_after_overlay_dismiss_recovery(self) -> None:
        runner = _RecoveryTrackingRunner()
        agent = _FakeAgent(
            [
                AgentDecision(action="click", target="Continue", reason="Try the primary CTA."),
                AgentDecision(action="finish", reason="The mission is complete."),
            ]
        )
        callbacks = _CallbackRecorder()
        callbacks.recovery_outcome = StructuredRecoveryOutcome(
            recovered=True,
            escalated=False,
            failure_mode="hidden_control",
            failure_category="hidden_element",
            playbook="generic",
            strategy="dismiss_overlay",
            reason="Closed the blocking drawer.",
        )

        completed_steps = await runner.run_agent(
            goal="Complete the mission",
            stop_condition="Done",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=3,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 1)
        self.assertEqual(len(callbacks.recovery_requests), 1)
        self.assertEqual(len(callbacks.completed), 1)
        self.assertTrue(
            any(
                "Retrying the interrupted browser action once" in message
                for level, message, _ in callbacks.logs
                if level == "info"
            )
        )

    async def test_run_agent_stops_when_opened_link_satisfies_stop_condition(self) -> None:
        runner = _StopConditionTrackingRunner()
        agent = _FakeAgent(
            [
                AgentDecision(
                    action="click",
                    target="https://link.lofigirl.com/m/music",
                    reason="Open the first link shown in the description.",
                )
            ]
        )
        callbacks = _CallbackRecorder()

        completed_steps = await runner.run_agent(
            goal="Expand the video description and open the first link",
            stop_condition="Stop when link is open",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=3,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 1)
        self.assertEqual(runner.page.url, "https://link.lofigirl.com/m/music")
        self.assertEqual(len(callbacks.completed), 1)
        self.assertTrue(
            any(
                "Stop condition satisfied after step 1" in message
                for level, message, _ in callbacks.logs
                if level == "success"
            )
        )

    async def test_run_agent_can_reuse_current_page_for_follow_up_goal(self) -> None:
        runner = _StopConditionTrackingRunner()
        agent = _FakeAgent([AgentDecision(action="finish", reason="The follow-up goal is already complete.")])
        callbacks = _CallbackRecorder()

        completed_steps = await runner.run_agent(
            goal="Continue from the current page",
            stop_condition="Done",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=2,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
            start_from_current_page=True,
        )

        self.assertEqual(completed_steps, 0)
        self.assertNotIn(("goto", "https://www.youtube.com/watch?v=jfKfPfyJRdk", "domcontentloaded"), runner.page.events)
        self.assertTrue(
            any(
                "Reusing the current page for the follow-up goal." in message
                for level, message, _ in callbacks.logs
                if level == "info"
            )
        )

    async def test_run_agent_recovers_when_initial_page_load_crashes(self) -> None:
        runner = _InitialCrashRecoveryRunner()
        agent = _FakeAgent([AgentDecision(action="finish", reason="The page is ready after recovery.")])
        callbacks = _CallbackRecorder()

        completed_steps = await runner.run_agent(
            goal="Expand the video description and open the first link",
            stop_condition="Stop when link is open",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=2,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 0)
        self.assertIs(runner.page, runner.replacement_page)
        self.assertEqual(runner.context.created_pages, 1)  # type: ignore[union-attr]
        self.assertTrue(
            any(
                "crashed during the initial load" in message
                for level, message, _ in callbacks.logs
                if level == "warning"
            )
        )

    async def test_run_stops_plan_mode_once_completion_matches(self) -> None:
        runner = _PlanCompletionTrackingRunner()
        callbacks = _CallbackRecorder()

        completed_steps = await runner.run(
            plan=[
                BrowserPlanStep(
                    action="observe",
                    target="https://example.com/pricing",
                    description="Observe the pricing page.",
                ),
                BrowserPlanStep(
                    action="click",
                    target="Continue",
                    description="Continue to the next page.",
                ),
            ],
            goal="Inspect the pricing page",
            stop_condition="Stop when the pricing page is visible.",
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertEqual(completed_steps, 1)
        self.assertEqual(len(callbacks.completed), 1)
        self.assertTrue(
            any(
                metadata is not None
                and metadata.get("event") == "stop_condition"
                and metadata.get("status") == "matched"
                for _, _, metadata in callbacks.logs
            )
        )

    async def test_run_agent_emits_decision_and_stop_condition_metadata(self) -> None:
        runner = _StopConditionTrackingRunner()
        agent = _FakeAgent(
            [
                AgentDecision(
                    action="click",
                    target="https://link.lofigirl.com/m/music",
                    reason="Open the first link shown in the description.",
                )
            ]
        )
        callbacks = _CallbackRecorder()

        await runner.run_agent(
            goal="Expand the video description and open the first link",
            stop_condition="Stop when link is open",
            credentials_hint=None,
            agent=agent,  # type: ignore[arg-type]
            agent_config=BrowserAgentConfig(
                provider="openai",
                model="gpt-test",
                api_key="test-key",
                max_steps=3,
            ),
            page_lock=asyncio.Lock(),
            callbacks=callbacks.build(),
        )

        self.assertTrue(
            any(
                metadata is not None
                and metadata.get("event") == "model_decision"
                and metadata.get("action") == "click"
                for _, _, metadata in callbacks.logs
            )
        )
        self.assertTrue(
            any(
                metadata is not None
                and metadata.get("event") == "selector_resolution"
                and metadata.get("resolved_url") == "https://link.lofigirl.com/m/music"
                for _, _, metadata in callbacks.logs
            )
        )
        self.assertTrue(
            any(
                metadata is not None
                and metadata.get("event") == "stop_condition"
                and metadata.get("status") == "matched"
                for _, _, metadata in callbacks.logs
            )
        )


POPUP_INDEX_HTML = """<!doctype html>
<html lang="en">
  <body>
    <a href="/spotify.html" target="_blank" rel="noopener noreferrer">Spotify</a>
  </body>
</html>
"""

POPUP_TARGET_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Lofi Girl on Spotify</title>
  </head>
  <body>
    <h1>Lofi Girl on Spotify</h1>
  </body>
</html>
"""

SUI_ADDRESS = "0xdde1086c98c6023db8e3d8267992e4c9aeba3d0271f6bac85dc2f6daa8301c77"

SEARCH_INDEX_HTML = f"""<!doctype html>
<html lang="en">
  <head>
    <title>Suiscan Search Fixture</title>
    <style>
      body {{
        font-family: sans-serif;
        padding: 24px;
      }}
      .searchButton_button__3TIGs {{
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 8px;
        border: 1px solid #d0d7de;
        border-radius: 999px;
        padding: 12px 18px;
      }}
      #search-shell {{
        display: none;
        margin-top: 18px;
        max-width: 640px;
      }}
      #search-shell[data-open="true"] {{
        display: block;
      }}
      #search-results {{
        display: none;
        margin-top: 10px;
        border: 1px solid #d0d7de;
        border-radius: 12px;
        padding: 10px;
      }}
      #search-results[data-open="true"] {{
        display: block;
      }}
      #search-results a {{
        display: block;
        padding: 8px 10px;
      }}
    </style>
  </head>
  <body>
    <div
      class="searchButton_button__3TIGs"
      tabindex="0"
      aria-label="Search anything on Sui"
      title="Search anything on Sui"
    >
      Search anything on Sui
    </div>
    <section id="search-shell" role="dialog" aria-modal="true" aria-label="Search anything on Sui">
      <input
        id="search-input"
        type="search"
        name="search_query"
        placeholder="Search anything on Sui"
        aria-label="Search anything on Sui"
      />
      <div id="search-results" role="listbox" aria-label="Search results">
        <a id="account-result" role="option" href="/account/{SUI_ADDRESS}/">{SUI_ADDRESS}</a>
      </div>
    </section>
    <script>
      const address = "{SUI_ADDRESS}".toLowerCase();
      const trigger = document.querySelector(".searchButton_button__3TIGs");
      const shell = document.getElementById("search-shell");
      const input = document.getElementById("search-input");
      const results = document.getElementById("search-results");
      const openSearch = () => {{
        shell.setAttribute("data-open", "true");
        input.focus();
      }};
      trigger.addEventListener("click", openSearch);
      trigger.addEventListener("keydown", (event) => {{
        if (event.key === "Enter" || event.key === " ") {{
          event.preventDefault();
          openSearch();
        }}
      }});
      document.addEventListener("keydown", (event) => {{
        if (event.key === "Escape") {{
          shell.removeAttribute("data-open");
          results.removeAttribute("data-open");
        }}
      }});
      input.addEventListener("input", () => {{
        const value = input.value.trim().toLowerCase();
        if (value && address.includes(value)) {{
          results.setAttribute("data-open", "true");
        }} else {{
          results.removeAttribute("data-open");
        }}
      }});
    </script>
  </body>
</html>
"""

SEARCH_RESULT_HTML = f"""<!doctype html>
<html lang="en">
  <head>
    <title>Account {SUI_ADDRESS}</title>
  </head>
  <body>
    <h1>{SUI_ADDRESS}</h1>
  </body>
</html>
"""

ACCOUNT_TABS_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Account Fixture</title>
    <style>
      body {
        font-family: sans-serif;
        padding: 24px;
      }
      [role="tablist"] {
        display: flex;
        gap: 12px;
        margin: 20px 0;
      }
      [role="tab"] {
        cursor: pointer;
        padding: 10px 14px;
        border: 1px solid #d0d7de;
        border-radius: 999px;
      }
      [role="tab"][aria-selected="true"] {
        background: #111827;
        border-color: #111827;
        color: #ffffff;
      }
      [role="tabpanel"] {
        display: none;
        margin-top: 16px;
      }
      [role="tabpanel"][data-open="true"] {
        display: block;
      }
    </style>
  </head>
  <body>
    <h1>Account Overview</h1>
    <p>Use the account tabs to switch between sections.</p>
    <div role="tablist" aria-label="Account sections">
      <div
        id="overview-tab"
        role="tab"
        aria-selected="true"
        aria-controls="overview-panel"
        tabindex="0"
      >
        Overview
      </div>
      <div
        id="activity-tab"
        role="tab"
        aria-selected="false"
        aria-controls="activity-panel"
        tabindex="0"
      >
        Activity
      </div>
    </div>
    <section id="overview-panel" role="tabpanel" data-open="true">
      <h2>Overview Panel</h2>
      <p>Overview content is visible by default.</p>
    </section>
    <section id="activity-panel" role="tabpanel">
      <h2>Activity Panel</h2>
      <p>Recent transfers and account activity appear here.</p>
    </section>
    <script>
      const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
      const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));
      const activateTab = (tab) => {
        const panelId = tab.getAttribute("aria-controls");
        tabs.forEach((candidate) => {
          const selected = candidate === tab;
          candidate.setAttribute("aria-selected", selected ? "true" : "false");
        });
        panels.forEach((panel) => {
          if (panel.id === panelId) {
            panel.setAttribute("data-open", "true");
          } else {
            panel.removeAttribute("data-open");
          }
        });
      };
      tabs.forEach((tab) => {
        tab.addEventListener("click", () => activateTab(tab));
        tab.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            activateTab(tab);
          }
        });
      });
    </script>
  </body>
</html>
"""


class PlaywrightPopupHandlingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._site = _LocalHtmlSite(
            {
                "index.html": POPUP_INDEX_HTML,
                "spotify.html": POPUP_TARGET_HTML,
            }
        )
        self.site_url = self._site.start()

    async def asyncTearDown(self) -> None:
        self._site.close()

    async def test_click_target_promotes_popup_to_active_page(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            resolution = await runner._click_target("Spotify")
            current_url = runner.page.url
            current_title = await runner.page.title()
        finally:
            await runner.stop()

        self.assertIsNotNone(resolution.strategy)
        self.assertTrue(resolution.strategy.endswith("_popup"))
        self.assertIsNotNone(resolution.resolved_url)
        self.assertTrue(resolution.resolved_url.endswith("/spotify.html"))
        self.assertEqual(resolution.resolved_url, current_url)
        self.assertEqual(current_title, "Lofi Girl on Spotify")

    async def test_click_target_explicit_selector_handles_target_blank_link(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            resolution = await runner._click_target('a[href="/spotify.html"]')
        finally:
            current_url = runner.page.url
            await runner.stop()

        self.assertEqual(resolution.strategy, "explicit_selector_popup")
        self.assertEqual(resolution.resolved_url, current_url)
        self.assertTrue(current_url.endswith("/spotify.html"))


class PlaywrightIntentExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._site = _LocalHtmlSite(
            {
                "index.html": SEARCH_INDEX_HTML,
                f"account/{SUI_ADDRESS}/index.html": SEARCH_RESULT_HTML,
            }
        )
        self.site_url = self._site.start()

    async def asyncTearDown(self) -> None:
        self._site.close()

    async def test_type_target_triggers_search_surface_and_selects_result(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            resolution = await runner._type_target("Search anything on Sui", SUI_ADDRESS)
            current_url = runner.page.url
            current_title = await runner.page.title()
        finally:
            await runner.stop()

        self.assertEqual(resolution.intent, "search")
        self.assertEqual(resolution.strategy, "autocomplete_result")
        self.assertEqual(resolution.selected_result, SUI_ADDRESS)
        self.assertGreaterEqual(resolution.fallback_depth, 2)
        self.assertTrue(
            any('div[aria-label="Search anything on Sui"]' == selector for selector in resolution.attempted_selectors)
        )
        self.assertTrue(any("search-input" in selector for selector in resolution.attempted_selectors))
        self.assertTrue(current_url.endswith(f"/account/{SUI_ADDRESS}/"))
        self.assertEqual(current_title, f"Account {SUI_ADDRESS}")

    async def test_open_target_uses_known_route_fallback_for_suiscan_addresses(self) -> None:
        runner = _IntentFallbackTrackingRunner(site_url="https://suiscan.xyz")

        resolution = await runner._open_target(SUI_ADDRESS)

        self.assertEqual(resolution.intent, "open")
        self.assertEqual(resolution.strategy, "known_route_fallback")
        self.assertEqual(
            resolution.resolved_url,
            f"https://suiscan.xyz/mainnet/account/{SUI_ADDRESS}",
        )
        self.assertEqual(
            runner.page.url,
            f"https://suiscan.xyz/mainnet/account/{SUI_ADDRESS}",
        )

    async def test_evaluate_completion_matches_visible_page_state(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(f"{self.site_url}account/{SUI_ADDRESS}/", wait_until="domcontentloaded")
            evaluation = await runner.evaluate_completion(
                goal="Inspect the account page",
                stop_condition=f"Stop when the account {SUI_ADDRESS} is visible.",
            )
        finally:
            await runner.stop()

        self.assertTrue(evaluation.matched)
        self.assertIn(evaluation.reason, {"page_state_phrase_match", "page_state_token_match"})

    async def test_wait_for_interactive_snapshot_ref_resolves_against_current_snapshot(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        callbacks = _CallbackRecorder()
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            await runner._click_target("Search anything on Sui")
            snapshot = await runner.capture_snapshot()
            input_ref = next(
                target["ref"]
                for target in snapshot.to_context()["targets"]
                if target["kind"] == "input" and target["label"] == "Search anything on Sui"
            )
            resolution = await runner._execute_agent_action(
                decision=AgentDecision(
                    action="wait_for",
                    target=str(input_ref),
                    ref=str(input_ref),
                    wait_kind="interactive",
                ),
                callbacks=callbacks.build(),
            )
        finally:
            await runner.stop()

        self.assertEqual(resolution.strategy, "interactive_snapshot_ref")
        self.assertEqual(resolution.snapshot_ref, str(input_ref))


class PlaywrightFollowUpTabTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._site = _LocalHtmlSite({"index.html": ACCOUNT_TABS_HTML})
        self.site_url = self._site.start()

    async def asyncTearDown(self) -> None:
        self._site.close()

    async def test_describe_current_page_surfaces_visible_tabs_for_follow_up_goals(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            page_context = await runner.describe_current_page()
        finally:
            await runner.stop()

        self.assertIn("Activity", page_context["tabs"])
        self.assertIn("Activity", page_context["buttons"])
        self.assertTrue(
            any(
                affordance.get("label") == "Activity"
                and affordance.get("role") == "tab"
                and affordance.get("type") == "click"
                for affordance in page_context["affordances"]
            )
        )
        self.assertTrue(
            any("Activity" in line for line in page_context.get("snapshot_lines", []))
        )

    async def test_click_target_can_activate_role_tab_follow_up_control(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            resolution = await runner._click_target("Activity")
            active_tab = await runner.page.locator('[role="tab"][aria-selected="true"]').inner_text()
            activity_panel_visible = await runner.page.locator("#activity-panel").is_visible()
        finally:
            await runner.stop()

        self.assertIn(resolution.strategy, {"affordance_semantic", "role_tab", "fuzzy_button_match"})
        self.assertEqual(active_tab.strip(), "Activity")
        self.assertTrue(activity_panel_visible)

    async def test_click_snapshot_ref_can_activate_role_tab(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        callbacks = _CallbackRecorder()
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            page_context = await runner.describe_current_page()
            activity_ref = next(
                target["ref"]
                for target in page_context["snapshot"]["targets"]
                if target["label"] == "Activity"
            )
            resolution = await runner._execute_agent_action(
                decision=AgentDecision(
                    action="click_ref",
                    target=str(activity_ref),
                    ref=str(activity_ref),
                ),
                callbacks=callbacks.build(),
            )
            active_tab = await runner.page.locator('[role="tab"][aria-selected="true"]').inner_text()
            activity_panel_visible = await runner.page.locator("#activity-panel").is_visible()
        finally:
            await runner.stop()

        self.assertEqual(resolution.strategy, "snapshot_ref")
        self.assertEqual(resolution.snapshot_ref, str(activity_ref))
        self.assertEqual(active_tab.strip(), "Activity")
        self.assertTrue(activity_panel_visible)

    async def test_capture_snapshot_reuses_refs_across_reload(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            first_snapshot = await runner.capture_snapshot()
            await runner.page.reload(wait_until="domcontentloaded")
            runner._last_ready_url = None
            runner._last_ready_at = None
            runner._invalidate_observation_cache()
            second_snapshot = await runner.capture_snapshot()
        finally:
            await runner.stop()

        first_activity_ref = next(
            target["ref"]
            for target in first_snapshot.to_context()["targets"]
            if target["label"] == "Activity"
        )
        second_activity_ref = next(
            target["ref"]
            for target in second_snapshot.to_context()["targets"]
            if target["label"] == "Activity"
        )
        self.assertEqual(first_activity_ref, second_activity_ref)


class PlaywrightSecurityTests(unittest.TestCase):
    def test_ssrf_guard_blocks_private_metadata_host(self) -> None:
        runner = PlaywrightPlanRunner(site_url="https://example.com", screenshot_interval_seconds=0)

        self.assertTrue(runner._is_ssrf_blocked("http://169.254.169.254/latest/meta-data/"))

    def test_ssrf_guard_allows_current_local_fixture_origin(self) -> None:
        runner = PlaywrightPlanRunner(
            site_url="http://127.0.0.1:3000",
            screenshot_interval_seconds=0,
        )

        self.assertFalse(runner._is_ssrf_blocked("http://127.0.0.1:3000/dashboard"))


if __name__ == "__main__":
    unittest.main()
