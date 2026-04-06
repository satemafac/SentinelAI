from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models.base import Base
from backend.persistence import RunStore
from backend.schemas import RunTelemetrySummary


class RunStoreTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            future=True,
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(engine)
        self.session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
        self.store = RunStore(self.session_factory, Path(self._tempdir.name))
        self.store.create_mission_run(
            mission_id="mission-1",
            run_id="run-1",
            site_url="https://example.com",
            goal="Open the search control",
            stop_condition="Stop when the account page is open.",
            total_steps=4,
        )

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def test_get_run_logs_preserves_event_metadata(self) -> None:
        timestamp = datetime.now(timezone.utc)
        self.store.append_log(
            log_id="log-1",
            run_id="run-1",
            level="info",
            message="Decision 1 selected click.",
            timestamp=timestamp,
            metadata={
                "event": "model_decision",
                "latency_ms": 180,
                "action": "click",
                "target": "Search anything on Sui",
            },
        )

        response = self.store.get_run_logs("run-1")

        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(response.entries[0].metadata, {
            "event": "model_decision",
            "latency_ms": 180,
            "action": "click",
            "target": "Search anything on Sui",
        })

    def test_summary_and_snapshot_include_stored_telemetry(self) -> None:
        telemetry = RunTelemetrySummary(
            phase_durations_ms={"discovery": 1200, "planning": 800},
            decision_count=2,
            avg_decision_latency_ms=175.0,
            last_decision_latency_ms=190,
            last_decision_action="click",
            last_decision_target="Search anything on Sui",
            last_resolved_selector="div.searchButton_button__3TIGs",
            last_selector_strategy="pseudo_button_text",
            total_budget_ms=30_000,
            remaining_budget_ms=12_000,
            recovery_reserve_ms=6_000,
            remaining_recovery_reserve_ms=6_000,
            phase_budgets_ms={"discovery": 5_000, "planning": 5_000, "browser_execution": 14_000, "recovery": 6_000},
            phase_spent_ms={"discovery": 1_200, "planning": 800},
            phase_remaining_ms={"discovery": 3_800, "planning": 4_200, "browser_execution": 14_000, "recovery": 6_000},
            stop_condition_checks=2,
            stop_condition_matches=1,
            last_stop_condition_status="matched",
            last_stop_condition_reason="decision_target_match",
            failure_counts={"affordance_miss": 1},
            last_failure_category="affordance_miss",
            last_failure_message="Could not click target: Search anything on Sui",
        )
        self.store.sync_run_state(
            run_id="run-1",
            status="completed",
            current_step=2,
            total_steps=2,
            current_step_label="Stop condition satisfied.",
            telemetry_summary=telemetry.model_dump(mode="json"),
        )

        summary = self.store.get_run_summary("run-1")
        snapshot = self.store.get_snapshot("run-1")

        self.assertIsNotNone(summary)
        self.assertIsNotNone(snapshot)
        assert summary is not None
        assert snapshot is not None
        self.assertEqual(summary.telemetry.last_selector_strategy, "pseudo_button_text")
        self.assertEqual(summary.telemetry.failure_counts["affordance_miss"], 1)
        self.assertEqual(summary.telemetry.remaining_budget_ms, 12_000)
        self.assertEqual(snapshot.telemetry.decision_count, 2)
        self.assertEqual(snapshot.telemetry.last_stop_condition_status, "matched")
        self.assertEqual(snapshot.telemetry.remaining_recovery_reserve_ms, 6_000)

    def test_snapshot_preserves_browser_agent_budget(self) -> None:
        self.store.create_mission_run(
            mission_id="mission-2",
            run_id="run-2",
            site_url="https://example.com",
            goal="Inspect the pricing page",
            stop_condition="Stop when the pricing table is visible.",
            total_steps=10,
            planner_provider="openai",
            planner_model="gpt-test",
            max_agent_steps=12,
        )

        snapshot = self.store.get_snapshot("run-2")

        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.execution_mode, "browser_agent")
        self.assertEqual(snapshot.max_agent_steps, 12)


if __name__ == "__main__":
    unittest.main()
