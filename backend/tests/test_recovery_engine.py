from __future__ import annotations

import unittest

from backend.agents.browser_agent import AgentDecision
from backend.browser.recovery_engine import StructuredRecoveryEngine


ADDRESS = "0xdde1086c98c6023db8e3d8267992e4c9aeba3d0271f6bac85dc2f6daa8301c77"


class _FakeKeyboard:
    def __init__(self, events: list[object]) -> None:
        self._events = events

    async def press(self, key: str) -> None:
        self._events.append(("press", key))


class _FakePage:
    def __init__(self, events: list[object]) -> None:
        self._events = events
        self.keyboard = _FakeKeyboard(events)

    async def wait_for_timeout(self, duration_ms: int) -> None:
        self._events.append(("timeout", duration_ms))

    async def reload(self, wait_until: str | None = None) -> None:
        self._events.append(("reload", wait_until))

    async def go_back(self, wait_until: str | None = None) -> None:
        self._events.append(("go_back", wait_until))


class _FakeRunner:
    def __init__(self, *, site_url: str, page_context: dict[str, object]) -> None:
        self.site_url = site_url
        self.page_context = page_context
        self.events: list[object] = []
        self.page = _FakePage(self.events)
        self.opened_targets: list[str] = []
        self.clicked_targets: list[str] = []
        self.typed_targets: list[tuple[str, str]] = []
        self.scrolled: list[int] = []
        self.fail_click = False

    async def describe_current_page(self) -> dict[str, object]:
        return self.page_context

    async def _wait_for_page_ready(self) -> None:
        return None

    async def _scroll_page(self, delta_y: int) -> None:
        self.scrolled.append(delta_y)
        if self.fail_click:
            raise RuntimeError("scroll blocked")

    async def _open_target(self, target: str):
        self.opened_targets.append(target)
        return None

    async def _click_target(self, target: str):
        self.clicked_targets.append(target)
        if self.fail_click:
            raise RuntimeError("button missing")
        return None

    async def _type_target(self, target: str, text_value: str):
        self.typed_targets.append((target, text_value))
        return None


class _DismissibleOverlayRunner(_FakeRunner):
    def __init__(self) -> None:
        super().__init__(
            site_url="https://example.com",
            page_context={
                "buttons": ["Launch Applicant Questionnaire"],
                "links": [],
                "overlay_states": [],
                "active_overlays": [],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Close messages",
                        "selector": "button[aria-label='Close messages']",
                        "signals": [],
                        "confidence": 0.98,
                        "role": "button",
                    },
                    {
                        "type": "click",
                        "label": "Launch Applicant Questionnaire",
                        "selector": "#launch-questionnaire",
                        "signals": [],
                        "confidence": 0.82,
                        "role": "button",
                    },
                ],
            },
        )

    async def describe_current_page(self) -> dict[str, object]:
        if self.clicked_targets:
            return {
                "buttons": ["Launch Applicant Questionnaire"],
                "links": [],
                "overlay_states": [],
                "active_overlays": [],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Launch Applicant Questionnaire",
                        "selector": "#launch-questionnaire",
                        "signals": [],
                        "confidence": 0.82,
                        "role": "button",
                    }
                ],
            }
        return self.page_context


class _SnapshotDismissibleOverlayRunner(_FakeRunner):
    def __init__(self) -> None:
        super().__init__(
            site_url="https://example.com",
            page_context={
                "buttons": ["Launch Applicant Questionnaire"],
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
                        "label": "Launch Applicant Questionnaire",
                        "selector": "#launch-questionnaire",
                        "signals": [],
                        "confidence": 0.82,
                        "role": "button",
                    }
                ],
                "snapshot": {
                    "count": 2,
                    "lines": [
                        '17: click "Launch Applicant Questionnaire"',
                        '18: click "Close messages drawer overlay"',
                    ],
                    "targets": [
                        {
                            "ref": 17,
                            "category": "candidate",
                            "kind": "click",
                            "label": "Launch Applicant Questionnaire",
                            "selector": "#launch-questionnaire",
                            "description": "Clickable control",
                            "role": "button",
                            "signals": [],
                        },
                        {
                            "ref": 18,
                            "category": "candidate",
                            "kind": "click",
                            "label": "Close messages drawer overlay",
                            "selector": 'div[aria-label="Close messages drawer overlay"]',
                            "description": "Backdrop control for the messages drawer",
                            "role": "button",
                            "signals": ["overlay_child"],
                        },
                    ],
                },
            },
        )

    async def describe_current_page(self) -> dict[str, object]:
        if self.clicked_targets:
            return {
                "buttons": ["Launch Applicant Questionnaire"],
                "links": [],
                "inputs": [],
                "overlay_states": [],
                "active_overlays": [],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Launch Applicant Questionnaire",
                        "selector": "#launch-questionnaire",
                        "signals": [],
                        "confidence": 0.82,
                        "role": "button",
                    }
                ],
                "snapshot": {
                    "count": 1,
                    "lines": ['17: click "Launch Applicant Questionnaire"'],
                    "targets": [
                        {
                            "ref": 17,
                            "category": "candidate",
                            "kind": "click",
                            "label": "Launch Applicant Questionnaire",
                            "selector": "#launch-questionnaire",
                            "description": "Clickable control",
                            "role": "button",
                            "signals": [],
                        }
                    ],
                },
            }
        return self.page_context


class StructuredRecoveryEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_classifier_uses_explorer_search_playbook_for_address_goal(self) -> None:
        runner = _FakeRunner(
            site_url="https://suiscan.xyz",
            page_context={
                "buttons": [],
                "links": [],
                "overlay_states": [],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Search anything on Sui",
                        "signals": ["search_keyword"],
                    }
                ],
            },
        )
        engine = StructuredRecoveryEngine(runner)

        classification = engine.classify(
            goal=f"Search for {ADDRESS} on mainnet",
            stop_condition="Stop when the account page is open.",
            decision=AgentDecision(action="click", target="Search anything on Sui"),
            error=ValueError("Could not click target: Search anything on Sui"),
            page_context=runner.page_context,
        )

        self.assertEqual(classification.playbook, "explorer_search")
        self.assertEqual(classification.failure_mode, "affordance_miss")
        self.assertEqual(classification.query, ADDRESS)

    async def test_classifier_uses_login_modal_playbook_when_login_controls_exist(self) -> None:
        runner = _FakeRunner(
            site_url="https://example.com",
            page_context={
                "buttons": ["Sign in", "Continue with Google"],
                "links": [],
                "overlay_states": [],
                "affordances": [],
            },
        )
        engine = StructuredRecoveryEngine(runner)

        classification = engine.classify(
            goal="Sign in with Google",
            stop_condition="Stop when the dashboard is visible.",
            decision=AgentDecision(action="click", target="Continue with Google"),
            error=ValueError("Could not click target: Continue with Google"),
            page_context=runner.page_context,
        )

        self.assertEqual(classification.playbook, "login_modal")
        self.assertIn(classification.failure_mode, {"login_modal", "hidden_control"})
        self.assertEqual(classification.primary_target, "Sign in")

    async def test_classifier_prefers_overlay_recovery_over_submit_for_unrelated_click(self) -> None:
        runner = _FakeRunner(
            site_url="https://suiscan.xyz",
            page_context={
                "buttons": ["Search"],
                "tabs": ["Portfolio", "Activity"],
                "links": [],
                "overlay_states": [],
                "active_overlays": [
                    {
                        "selector": "#search-dialog",
                        "role": "dialog",
                        "label": "Search anything on Sui",
                    }
                ],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Activity",
                        "signals": [],
                    }
                ],
            },
        )
        engine = StructuredRecoveryEngine(runner)

        classification = engine.classify(
            goal="Click on the activity tab",
            stop_condition="Stop when the Activity tab is open.",
            decision=AgentDecision(action="click", target="Activity"),
            error=ValueError("Could not click target: Activity"),
            page_context=runner.page_context,
        )

        self.assertEqual(classification.playbook, "generic")
        self.assertEqual(classification.failure_mode, "hidden_control")

    async def test_attempt_applies_known_direct_route_for_explorer_playbook(self) -> None:
        runner = _FakeRunner(
            site_url="https://suiscan.xyz",
            page_context={
                "buttons": [],
                "links": [],
                "overlay_states": [],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Search anything on Sui",
                        "signals": ["search_keyword"],
                    }
                ],
            },
        )
        logs: list[tuple[str, str, dict[str, object] | None]] = []
        engine = StructuredRecoveryEngine(runner)

        outcome = await engine.attempt(
            goal=f"Search for {ADDRESS} on mainnet",
            stop_condition="Stop when the account page is open.",
            decision=AgentDecision(action="click", target="Search anything on Sui"),
            error=ValueError("Could not click target: Search anything on Sui"),
            log=lambda level, message, metadata=None: _record_log(logs, level, message, metadata),
            recovery_attempt=1,
        )

        self.assertTrue(outcome.recovered)
        self.assertEqual(outcome.playbook, "explorer_search")
        self.assertEqual(outcome.strategy, "known_direct_route")
        self.assertEqual(
            runner.opened_targets,
            [f"https://suiscan.xyz/mainnet/account/{ADDRESS}"],
        )
        self.assertTrue(
            any(metadata and metadata.get("status") == "applied" for _, _, metadata in logs)
        )

    async def test_attempt_clicks_close_affordance_when_overlay_panel_blocks_page(self) -> None:
        runner = _DismissibleOverlayRunner()
        logs: list[tuple[str, str, dict[str, object] | None]] = []
        engine = StructuredRecoveryEngine(runner)

        outcome = await engine.attempt(
            goal="Launch the applicant questionnaire",
            stop_condition="Stop when the questionnaire is visible.",
            decision=AgentDecision(action="click", target="Launch Applicant Questionnaire"),
            error=ValueError("Could not click target: Launch Applicant Questionnaire"),
            log=lambda level, message, metadata=None: _record_log(logs, level, message, metadata),
            recovery_attempt=1,
        )

        self.assertTrue(outcome.recovered)
        self.assertEqual(outcome.strategy, "dismiss_overlay")
        self.assertEqual(runner.clicked_targets, ["button[aria-label='Close messages']"])
        self.assertTrue(
            any(metadata and metadata.get("status") == "applied" for _, _, metadata in logs)
        )

    async def test_attempt_uses_snapshot_overlay_close_target_when_affordance_list_misses_it(self) -> None:
        runner = _SnapshotDismissibleOverlayRunner()
        logs: list[tuple[str, str, dict[str, object] | None]] = []
        engine = StructuredRecoveryEngine(runner)

        outcome = await engine.attempt(
            goal="Launch the applicant questionnaire",
            stop_condition="Stop when the questionnaire is visible.",
            decision=AgentDecision(action="click", target="Launch Applicant Questionnaire"),
            error=ValueError(
                'Locator.click: Timeout 30000ms exceeded because "Close messages drawer overlay" intercepts pointer events'
            ),
            log=lambda level, message, metadata=None: _record_log(logs, level, message, metadata),
            recovery_attempt=1,
        )

        self.assertTrue(outcome.recovered)
        self.assertEqual(outcome.strategy, "dismiss_overlay")
        self.assertEqual(
            runner.clicked_targets,
            ['div[aria-label="Close messages drawer overlay"]'],
        )

    async def test_attempt_keeps_visible_login_modal_open_when_auth_inputs_are_present(self) -> None:
        runner = _FakeRunner(
            site_url="https://example.com",
            page_context={
                "buttons": ["Sign in another way", "Email"],
                "links": [],
                "inputs": [
                    {
                        "label": "Enter your email",
                        "selector": 'input[placeholder="Enter your email"]',
                        "type": "email",
                    },
                    {
                        "label": "Enter your password",
                        "selector": 'input[placeholder="Enter your password"]',
                        "type": "password",
                    },
                ],
                "overlay_states": [],
                "active_overlays": [
                    {
                        "selector": "div[role='dialog']",
                        "role": "dialog",
                        "label": "Sign in with email",
                    }
                ],
                "affordances": [
                    {
                        "type": "click",
                        "label": "Email",
                        "selector": 'button[data-testid="Login-emailButton"]',
                        "signals": ["overlay_child"],
                        "confidence": 0.95,
                        "role": "button",
                    }
                ],
            },
        )
        logs: list[tuple[str, str, dict[str, object] | None]] = []
        engine = StructuredRecoveryEngine(runner)

        outcome = await engine.attempt(
            goal="Sign in with email",
            stop_condition="Stop when the dashboard is visible.",
            decision=AgentDecision(action="click", target="Email"),
            error=ValueError("Locator.click: dialog intercepts pointer events"),
            log=lambda level, message, metadata=None: _record_log(logs, level, message, metadata),
            recovery_attempt=1,
        )

        self.assertTrue(outcome.recovered)
        self.assertEqual(outcome.strategy, "wait_short")
        self.assertEqual(runner.clicked_targets, [])
        self.assertIn(("timeout", 200), runner.events)

    async def test_attempt_escalates_after_bounded_generic_failures(self) -> None:
        runner = _FakeRunner(
            site_url="https://example.com",
            page_context={
                "buttons": [],
                "links": [],
                "overlay_states": [],
                "affordances": [],
            },
        )
        runner.fail_click = True
        logs: list[tuple[str, str, dict[str, object] | None]] = []
        engine = StructuredRecoveryEngine(runner, max_strategy_attempts=2)

        outcome = await engine.attempt(
            goal="Click Continue",
            stop_condition="Stop when the next page is visible.",
            decision=AgentDecision(action="click", target="Continue"),
            error=ValueError("Could not click target: Continue"),
            log=lambda level, message, metadata=None: _record_log(logs, level, message, metadata),
            recovery_attempt=1,
        )

        self.assertFalse(outcome.recovered)
        self.assertTrue(outcome.escalated)
        self.assertGreaterEqual(len(outcome.attempted_strategies), 1)
        self.assertTrue(
            any(metadata and metadata.get("status") == "escalated" for _, _, metadata in logs)
        )


async def _record_log(
    logs: list[tuple[str, str, dict[str, object] | None]],
    level: str,
    message: str,
    metadata: dict[str, object] | None = None,
) -> None:
    logs.append((level, message, metadata))


if __name__ == "__main__":
    unittest.main()
