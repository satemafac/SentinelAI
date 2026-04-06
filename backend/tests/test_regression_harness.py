from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.qa.regression_harness import (
    DEFAULT_THRESHOLDS,
    MissionResult,
    ReliabilityThresholds,
    build_canonical_missions,
    evaluate_gate,
    run_regression_harness,
)


class RegressionHarnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_build_canonical_missions_covers_expected_flows(self) -> None:
        missions = build_canonical_missions()

        self.assertEqual(
            [mission.mission_id for mission in missions],
            [
                "explorer-autocomplete",
                "login-modal-recovery",
                "disclosure-first-link-popup",
            ],
        )

    async def test_evaluate_gate_rejects_failed_or_slow_missions(self) -> None:
        results = [
            MissionResult(
                mission_id="explorer-autocomplete",
                title="Explorer",
                category="explorer_search",
                passed=True,
                duration_ms=500,
                fallback_depth_max=2,
                recovery_count=0,
                operator_intervention_count=0,
                final_url="http://127.0.0.1/explorer/account/ok/",
                stop_condition_status="matched",
                stop_condition_reason="page_state_token_match",
            ),
            MissionResult(
                mission_id="login-modal-recovery",
                title="Login",
                category="login_modal",
                passed=False,
                duration_ms=25_000,
                fallback_depth_max=1,
                recovery_count=1,
                operator_intervention_count=0,
                final_url="http://127.0.0.1/login/",
                stop_condition_status="not_matched",
                stop_condition_reason="condition_not_met",
                failure="Stop condition was not satisfied.",
            ),
        ]

        gate = evaluate_gate(
            results,
            thresholds=ReliabilityThresholds(
                max_duration_ms=5_000,
                max_fallback_depth=3,
                max_operator_interventions=0,
                min_success_rate=1.0,
            ),
        )

        self.assertFalse(gate.passed)
        self.assertTrue(any("Success rate" in failure for failure in gate.failures))
        self.assertTrue(any("login-modal-recovery failed" in failure for failure in gate.failures))
        self.assertTrue(any("exceeded 5000ms" in failure for failure in gate.failures))

    async def test_run_regression_harness_executes_canonical_missions(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            output_dir = Path(tempdir)
            scorecard = await run_regression_harness(
                output_dir=output_dir,
                thresholds=DEFAULT_THRESHOLDS,
            )

            self.assertTrue((output_dir / "scorecard.json").exists())
            self.assertTrue((output_dir / "scorecard.md").exists())

        self.assertTrue(scorecard.gate.passed, scorecard.gate.failures)
        self.assertEqual(scorecard.summary.total_missions, 3)
        self.assertEqual(scorecard.summary.failed_missions, 0)
        self.assertEqual(scorecard.summary.total_operator_interventions, 0)
        self.assertGreaterEqual(scorecard.summary.total_recovery_count, 1)


if __name__ == "__main__":
    unittest.main()
