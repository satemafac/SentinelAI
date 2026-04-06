from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from fastapi import WebSocketDisconnect

from backend.api import runs as runs_api
from backend.schemas import InterventionAck, RunSnapshot


class _FakeWebSocket:
    def __init__(self, messages: list[dict[str, object]]) -> None:
        self._messages = list(messages)
        self.sent: list[dict[str, object]] = []

    async def receive_json(self) -> dict[str, object]:
        if not self._messages:
            raise WebSocketDisconnect()
        return self._messages.pop(0)

    async def send_json(self, payload: dict[str, object]) -> None:
        self.sent.append(payload)


class RunSocketTests(unittest.IsolatedAsyncioTestCase):
    def _build_snapshot(self) -> RunSnapshot:
        return RunSnapshot(
            mission_id="mission-1",
            run_id="run-123",
            site_url="https://example.com",
            goal="Complete the example goal",
            stop_condition="Done",
            planner_provider="openai",
            planner_model="gpt-test",
            execution_mode="browser_agent",
            status="running",
            current_step=1,
            total_steps=5,
            current_step_label="Loading page",
            logs=[],
            updated_at="16:00:00 UTC",
            last_intervention=None,
            recent_interventions=[],
            stream_status="live",
            stream_available=True,
            stream_issue=None,
            stream_age_seconds=0.3,
            latest_frame_at="16:00:00 UTC",
            recovery_state="idle",
            recovery_attempts=0,
            last_agent_error=None,
        )

    async def test_socket_normalizes_structured_commands_before_execution(self) -> None:
        websocket = _FakeWebSocket(
            [
                {
                    "type": "intervention",
                    "action": "wait",
                    "data": {"duration_ms": 1250},
                }
            ]
        )

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()) as register,
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()) as unregister,
            patch.object(
                runs_api.demo_manager,
                "prepare_socket_intervention",
                AsyncMock(return_value=None),
            ) as prepare_socket_intervention,
            patch.object(
                runs_api.demo_manager,
                "handle_intervention",
                AsyncMock(return_value=InterventionAck(message="Sent: wait 1250ms")),
            ) as handle_intervention,
            patch.object(
                runs_api.demo_manager,
                "finalize_socket_intervention",
                Mock(side_effect=lambda _run_id, request_id, ack: ack.model_copy(update={"request_id": request_id})),
            ) as finalize_socket_intervention,
        ):
            await runs_api.run_socket(websocket, "run-123")

        register.assert_awaited_once_with("run-123", websocket)
        unregister.assert_awaited_once_with("run-123", websocket)
        prepare_socket_intervention.assert_awaited_once_with("run-123", request_id=None, lease_id=None)
        handle_intervention.assert_awaited_once_with("run-123", "wait 1250ms")
        finalize_socket_intervention.assert_called_once()
        self.assertEqual(len(websocket.sent), 1)
        self.assertEqual(websocket.sent[0]["type"], "intervention_ack")
        self.assertEqual(websocket.sent[0]["message"], "Sent: wait 1250ms")
        self.assertEqual(websocket.sent[0]["status"], "completed")
        self.assertEqual(websocket.sent[0]["command"], "wait 1250ms")
        self.assertEqual(websocket.sent[0]["action"], "wait")
        self.assertFalse(websocket.sent[0]["queued"])
        self.assertIn("issued_at", websocket.sent[0])

    async def test_socket_rejects_invalid_payload_and_keeps_processing(self) -> None:
        websocket = _FakeWebSocket(
            [
                {
                    "type": "intervention",
                    "action": "click",
                    "data": {},
                },
                {
                    "type": "intervention",
                    "command": "pause",
                },
            ]
        )

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()) as register,
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()) as unregister,
            patch.object(
                runs_api.demo_manager,
                "prepare_socket_intervention",
                AsyncMock(return_value=None),
            ),
            patch.object(
                runs_api.demo_manager,
                "handle_intervention",
                AsyncMock(return_value=InterventionAck(message="Run paused.")),
            ) as handle_intervention,
            patch.object(
                runs_api.demo_manager,
                "finalize_socket_intervention",
                Mock(side_effect=lambda _run_id, request_id, ack: ack.model_copy(update={"request_id": request_id})),
            ),
        ):
            await runs_api.run_socket(websocket, "run-456")

        register.assert_awaited_once_with("run-456", websocket)
        unregister.assert_awaited_once_with("run-456", websocket)
        handle_intervention.assert_has_awaits([call("run-456", "pause")])
        self.assertEqual(len(websocket.sent), 2)
        self.assertEqual(websocket.sent[0]["type"], "intervention_ack")
        self.assertIn("Rejected:", str(websocket.sent[0]["message"]))
        self.assertIn("Click actions require coordinates or a selector.", str(websocket.sent[0]["message"]))
        self.assertEqual(websocket.sent[1]["type"], "intervention_ack")
        self.assertEqual(websocket.sent[1]["message"], "Run paused.")
        self.assertEqual(websocket.sent[1]["status"], "completed")
        self.assertEqual(websocket.sent[1]["command"], "pause")
        self.assertEqual(websocket.sent[1]["action"], "pause")
        self.assertFalse(websocket.sent[1]["queued"])

    async def test_socket_answers_ping_without_touching_runner(self) -> None:
        websocket = _FakeWebSocket([{"type": "ping"}])

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()) as register,
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()) as unregister,
            patch.object(runs_api.demo_manager, "handle_intervention", AsyncMock()) as handle_intervention,
            patch.object(runs_api.demo_manager, "observe_socket_heartbeat", AsyncMock(return_value=None)),
        ):
            await runs_api.run_socket(websocket, "run-789")

        register.assert_awaited_once_with("run-789", websocket)
        unregister.assert_awaited_once_with("run-789", websocket)
        handle_intervention.assert_not_awaited()
        self.assertEqual(websocket.sent[0]["type"], "pong")
        self.assertIn("timestamp", websocket.sent[0])

    async def test_socket_resyncs_current_snapshot(self) -> None:
        websocket = _FakeWebSocket([{"type": "resync"}])
        snapshot = self._build_snapshot()

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()) as register,
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()) as unregister,
            patch.object(runs_api.demo_manager, "observe_socket_heartbeat", AsyncMock(return_value=None)),
            patch.object(runs_api.demo_manager, "get_snapshot", AsyncMock(return_value=snapshot)) as get_snapshot,
        ):
            await runs_api.run_socket(websocket, "run-999")

        register.assert_awaited_once_with("run-999", websocket)
        unregister.assert_awaited_once_with("run-999", websocket)
        get_snapshot.assert_awaited_once_with("run-999")
        self.assertEqual(websocket.sent[0]["type"], "snapshot")
        self.assertEqual(websocket.sent[0]["payload"]["run_id"], "run-123")

    async def test_socket_normalizes_continue_goal_messages(self) -> None:
        websocket = _FakeWebSocket(
            [
                {
                    "type": "intervention",
                    "action": "continue_goal",
                    "data": {
                        "goal": "Inspect the pricing table",
                        "stop_condition": "Stop when the pricing comparison is visible.",
                    },
                }
            ]
        )

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()) as register,
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()) as unregister,
            patch.object(
                runs_api.demo_manager,
                "prepare_socket_intervention",
                AsyncMock(return_value=None),
            ),
            patch.object(
                runs_api.demo_manager,
                "handle_intervention",
                AsyncMock(return_value=InterventionAck(message="Continuing with goal phase 2: Inspect the pricing table")),
            ) as handle_intervention,
            patch.object(
                runs_api.demo_manager,
                "finalize_socket_intervention",
                Mock(side_effect=lambda _run_id, request_id, ack: ack.model_copy(update={"request_id": request_id})),
            ),
        ):
            await runs_api.run_socket(websocket, "run-goal")

        register.assert_awaited_once_with("run-goal", websocket)
        unregister.assert_awaited_once_with("run-goal", websocket)
        handle_intervention.assert_awaited_once_with(
            "run-goal",
            "continue goal :: Inspect the pricing table || Stop when the pricing comparison is visible.",
        )
        self.assertEqual(websocket.sent[0]["action"], "continue_goal")

    async def test_socket_normalizes_operator_takeover_messages(self) -> None:
        websocket = _FakeWebSocket(
            [
                {
                    "type": "intervention",
                    "action": "operator_takeover",
                    "data": {"note": "Solve the checkpoint manually"},
                }
            ]
        )

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()) as register,
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()) as unregister,
            patch.object(
                runs_api.demo_manager,
                "prepare_socket_intervention",
                AsyncMock(return_value=None),
            ),
            patch.object(
                runs_api.demo_manager,
                "handle_intervention",
                AsyncMock(return_value=InterventionAck(message="Operator takeover is active.")),
            ) as handle_intervention,
            patch.object(
                runs_api.demo_manager,
                "finalize_socket_intervention",
                Mock(side_effect=lambda _run_id, request_id, ack: ack.model_copy(update={"request_id": request_id})),
            ),
        ):
            await runs_api.run_socket(websocket, "run-operator")

        register.assert_awaited_once_with("run-operator", websocket)
        unregister.assert_awaited_once_with("run-operator", websocket)
        handle_intervention.assert_awaited_once_with(
            "run-operator",
            "operator takeover :: Solve the checkpoint manually",
        )
        self.assertEqual(websocket.sent[0]["action"], "operator_takeover")

    async def test_socket_short_circuits_when_control_plane_rejects_request(self) -> None:
        websocket = _FakeWebSocket(
            [
                {
                    "type": "intervention",
                    "request_id": "rq-stale",
                    "command": "pause",
                    "lease_id": "stale-lease",
                }
            ]
        )

        with (
            patch.object(runs_api.demo_manager, "register", AsyncMock()),
            patch.object(runs_api.demo_manager, "unregister", AsyncMock()),
            patch.object(
                runs_api.demo_manager,
                "prepare_socket_intervention",
                AsyncMock(
                    return_value=InterventionAck(
                        message="Rejected: This command belongs to an older browser lease. Resync before retrying.",
                        status="rejected",
                        request_id="rq-stale",
                        lease_id="live-lease",
                        sequence_number=9,
                    )
                ),
            ) as prepare_socket_intervention,
            patch.object(runs_api.demo_manager, "handle_intervention", AsyncMock()) as handle_intervention,
        ):
            await runs_api.run_socket(websocket, "run-stale")

        prepare_socket_intervention.assert_awaited_once_with(
            "run-stale",
            request_id="rq-stale",
            lease_id="stale-lease",
        )
        handle_intervention.assert_not_awaited()
        self.assertEqual(websocket.sent[0]["status"], "rejected")
        self.assertEqual(websocket.sent[0]["request_id"], "rq-stale")
        self.assertEqual(websocket.sent[0]["lease_id"], "live-lease")
        self.assertEqual(websocket.sent[0]["sequence_number"], 9)


if __name__ == "__main__":
    unittest.main()
