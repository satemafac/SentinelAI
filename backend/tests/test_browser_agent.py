from __future__ import annotations

import unittest

from backend.agents.browser_agent import (
    BrowserAgent,
    BrowserAgentConfig,
    _browser_agent_prompt,
    _extract_decision,
    _openai_message_text,
)
from backend.config import Settings


class _FakeResponse:
    status_code = 200
    headers: dict[str, str] = {}
    text = ""

    def json(self) -> dict[str, object]:
        return {
            "choices": [
                {
                    "message": {
                        "content": '{"action":"wait","target":"1000","text":"","reason":"pause briefly"}'
                    }
                }
            ]
        }


class _RecordingClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def post(self, url: str, *, headers: dict[str, str], json: dict[str, object]):
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "json": json,
            }
        )
        return _FakeResponse()


class BrowserAgentOpenAITests(unittest.TestCase):
    def test_openai_request_does_not_send_output_token_cap(self) -> None:
        settings = Settings(browser_agent_response_max_tokens=123)
        agent = BrowserAgent(settings)
        client = _RecordingClient()
        agent._http_client = client  # type: ignore[assignment]

        decision = agent.decide_next_action(
            goal="Open the first result",
            stop_condition="The destination page is visible",
            credentials_hint=None,
            page_context={
                "url": "https://example.com",
                "title": "Example",
                "headings": ["Example"],
                "buttons": ["Search"],
                "links": [],
                "inputs": [],
                "body_preview": "Example body",
            },
            history=["open homepage"],
            config=BrowserAgentConfig(
                provider="openai",
                model="gpt-5",
                api_key="test-key",
                max_steps=4,
            ),
        )

        payload = client.calls[0]["json"]
        self.assertNotIn("max_completion_tokens", payload)
        self.assertNotIn("max_tokens", payload)
        self.assertEqual(decision.action, "wait")

    def test_extract_decision_accepts_fenced_json(self) -> None:
        decision = _extract_decision(
            '```json\n{"action":"click","target":"Continue","text":"","reason":"Proceed"}\n```'
        )

        self.assertEqual(decision.action, "click")
        self.assertEqual(decision.target, "Continue")

    def test_openai_message_text_accepts_content_blocks(self) -> None:
        message = {
            "content": [
                {
                    "type": "output_text",
                    "text": '{"action":"finish","target":"","text":"","reason":"done"}',
                }
            ]
        }

        text = _openai_message_text(message)
        decision = _extract_decision(text)

        self.assertEqual(decision.action, "finish")

    def test_openai_message_text_accepts_tool_call_arguments(self) -> None:
        message = {
            "content": "",
            "tool_calls": [
                {
                    "type": "function",
                    "function": {
                        "name": "emit_decision",
                        "arguments": '{"action":"wait","target":"1200","text":"","reason":"page still loading"}',
                    },
                }
            ],
        }

        text = _openai_message_text(message)
        decision = _extract_decision(text)
        self.assertEqual(decision.action, "wait")
        self.assertEqual(decision.target, "1200")

    def test_openai_message_text_accepts_parsed_payload(self) -> None:
        message = {
            "content": "",
            "parsed": {
                "action": "click",
                "target": "Show more",
                "text": "",
                "reason": "Expand description.",
            },
        }

        text = _openai_message_text(message)
        decision = _extract_decision(text)
        self.assertEqual(decision.action, "click")
        self.assertEqual(decision.target, "Show more")

    def test_extract_decision_accepts_plain_text_fields(self) -> None:
        decision = _extract_decision(
            "Action: click\nTarget: Show more\nReason: Expand the description."
        )

        self.assertEqual(decision.action, "click")
        self.assertEqual(decision.target, "Show more")

    def test_extract_decision_accepts_cli_click_ref_command(self) -> None:
        decision = _extract_decision('click_ref 7 # open the activity tab')

        self.assertEqual(decision.action, "click_ref")
        self.assertEqual(decision.ref, "7")
        self.assertEqual(decision.target, "7")
        self.assertEqual(decision.reason, "open the activity tab")

    def test_extract_decision_accepts_cli_wait_command_with_timeout(self) -> None:
        decision = _extract_decision('wait_for visible 3 5s')

        self.assertEqual(decision.action, "wait_for")
        self.assertEqual(decision.wait_kind, "visible")
        self.assertEqual(decision.ref, "3")
        self.assertEqual(decision.timeout_ms, 5000)

    def test_extract_decision_accepts_cli_type_ref_command(self) -> None:
        decision = _extract_decision('type_ref 2 "hello world"')

        self.assertEqual(decision.action, "type_ref")
        self.assertEqual(decision.ref, "2")
        self.assertEqual(decision.text, "hello world")

    def test_extract_decision_error_includes_response_preview(self) -> None:
        with self.assertRaisesRegex(ValueError, r"Raw response preview:"):
            _extract_decision("I cannot comply with this request.")

    def test_prompt_adds_auth_guidance_when_credentials_are_present(self) -> None:
        prompt = _browser_agent_prompt(
            goal="Sign in and open the dashboard",
            stop_condition="Dashboard is visible",
            credentials_hint="Use demo@example.com / Password123!",
            page_context={
                "url": "https://example.com/login",
                "title": "Login",
                "inputs": [
                    {"label": "Email address", "type": "email", "selector": 'input[name="email"]'},
                    {"label": "Password", "type": "password", "selector": 'input[name="password"]'},
                ],
                "snapshot_lines": ['5: input textbox "Email address"', '6: input textbox "Password"'],
                "active_overlays": [],
                "body_preview": "Sign in to continue",
            },
            history=[],
            history_limit=6,
            body_preview_chars=900,
        )

        self.assertIn("- email: demo@example.com", prompt)
        self.assertIn("- password: Password123!", prompt)
        self.assertIn("Visible inputs:", prompt)
        self.assertIn("type_ref on the matching email/username and password refs", prompt)
