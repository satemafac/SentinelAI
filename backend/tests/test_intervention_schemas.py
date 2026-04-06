from __future__ import annotations

import unittest

from pydantic import ValidationError

from backend.schemas import InterventionMessage


class InterventionSchemaTests(unittest.TestCase):
    def test_legacy_shortcut_normalizes_to_action(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "command": " pause ",
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "pause")
        self.assertEqual(normalized.to_legacy_command(), "pause")

    def test_legacy_navigate_shorthand_normalizes_to_open_command(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "command": "navigate:https://example.com/dashboard",
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "open")
        self.assertEqual(normalized.url, "https://example.com/dashboard")
        self.assertEqual(normalized.to_legacy_command(), "open https://example.com/dashboard")

    def test_legacy_click_selector_shorthand_normalizes(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "command": "click:#description-inline-expander",
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "click")
        self.assertEqual(normalized.selector, "#description-inline-expander")
        self.assertEqual(normalized.to_legacy_command(), "click selector :: #description-inline-expander")

    def test_structured_type_message_normalizes_to_existing_command_format(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "action": "type",
                "data": {
                    "selector": "input[name=email]",
                    "text": "demo@example.com",
                },
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "type")
        self.assertEqual(normalized.to_legacy_command(), "type input[name=email] :: demo@example.com")

    def test_structured_wait_message_normalizes_to_wait_command(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "action": "wait",
                "data": {
                    "duration_ms": 1250,
                },
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "wait")
        self.assertEqual(normalized.duration_ms, 1250)
        self.assertEqual(normalized.to_legacy_command(), "wait 1250ms")

    def test_structured_operator_takeover_message_normalizes(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "action": "operator_takeover",
                "data": {
                    "note": "Solve the challenge manually",
                },
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "operator_takeover")
        self.assertEqual(normalized.note, "Solve the challenge manually")
        self.assertEqual(normalized.to_legacy_command(), "operator takeover :: Solve the challenge manually")

    def test_legacy_note_command_normalizes(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "command": "note :: solved captcha manually",
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "note")
        self.assertEqual(normalized.note, "solved captcha manually")
        self.assertEqual(normalized.to_legacy_command(), "note :: solved captcha manually")

    def test_structured_continue_goal_message_normalizes_with_optional_stop_condition(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "action": "continue_goal",
                "data": {
                    "goal": "Inspect the pricing page",
                    "stop_condition": "Stop when the pricing cards are visible.",
                },
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "continue_goal")
        self.assertEqual(normalized.goal, "Inspect the pricing page")
        self.assertEqual(
            normalized.to_legacy_command(),
            "continue goal :: Inspect the pricing page || Stop when the pricing cards are visible.",
        )

    def test_legacy_unknown_command_stays_raw(self) -> None:
        message = InterventionMessage.model_validate(
            {
                "type": "intervention",
                "command": "annotate element #submit",
            }
        )

        normalized = message.to_normalized_intervention()

        self.assertEqual(normalized.action, "raw")
        self.assertEqual(normalized.to_legacy_command(), "annotate element #submit")

    def test_structured_click_requires_selector_or_coordinates(self) -> None:
        with self.assertRaises(ValidationError):
            InterventionMessage.model_validate(
                {
                    "type": "intervention",
                    "action": "click",
                    "data": {},
                }
            )

    def test_message_rejects_mixed_legacy_and_structured_shape(self) -> None:
        with self.assertRaises(ValidationError):
            InterventionMessage.model_validate(
                {
                    "type": "intervention",
                    "command": "pause",
                    "action": "pause",
                }
            )


if __name__ == "__main__":
    unittest.main()
