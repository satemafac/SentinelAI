from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin

from backend.agents.browser_agent import AgentDecision
from backend.browser.playwright_runner import (
    ActionResolution,
    PlaywrightPlanRunner,
    StopConditionEvaluation,
)
from backend.browser.recovery_engine import StructuredRecoveryEngine


MISSION_ADDRESS = "0xdde1086c98c6023db8e3d8267992e4c9aeba3d0271f6bac85dc2f6daa8301c77"
DEFAULT_OUTPUT_DIR = Path("backend/artifacts/regression/latest")


@dataclass(slots=True, frozen=True)
class MissionExpectation:
    final_url_suffix: str
    selected_result: str | None = None
    min_recovery_count: int = 0
    max_operator_interventions: int = 0
    strategy_substring: str | None = None


MissionExecutor = Callable[
    ["PlaywrightPlanRunner", "MissionRecorder", str, "CanonicalMission"],
    Awaitable[StopConditionEvaluation],
]


@dataclass(slots=True, frozen=True)
class CanonicalMission:
    mission_id: str
    title: str
    category: str
    start_path: str
    goal: str
    stop_condition: str
    expectation: MissionExpectation
    executor: MissionExecutor


@dataclass(slots=True)
class MissionResult:
    mission_id: str
    title: str
    category: str
    passed: bool
    duration_ms: int
    fallback_depth_max: int
    recovery_count: int
    operator_intervention_count: int
    final_url: str
    stop_condition_status: str | None
    stop_condition_reason: str | None
    selector_strategies: list[str] = field(default_factory=list)
    selected_result: str | None = None
    failure: str | None = None


@dataclass(slots=True)
class ReliabilityThresholds:
    max_duration_ms: int = 20_000
    max_fallback_depth: int = 6
    max_operator_interventions: int = 0
    min_success_rate: float = 1.0


@dataclass(slots=True)
class ReliabilitySummary:
    total_missions: int
    passed_missions: int
    failed_missions: int
    success_rate: float
    total_duration_ms: int
    avg_duration_ms: float
    max_fallback_depth: int
    total_recovery_count: int
    total_operator_interventions: int


@dataclass(slots=True)
class ReliabilityGateResult:
    passed: bool
    thresholds: dict[str, float | int]
    failures: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ReliabilityScorecard:
    generated_at: str
    harness_version: str
    summary: ReliabilitySummary
    gate: ReliabilityGateResult
    missions: list[MissionResult]


DEFAULT_THRESHOLDS = ReliabilityThresholds()


class _QuietRequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return None


class FixtureSiteServer:
    def __init__(self, files: dict[str, str]) -> None:
        self._files = files
        self._tempdir = TemporaryDirectory()
        self._server: ThreadingHTTPServer | None = None
        self._thread: Thread | None = None
        self.base_url = ""

    def start(self) -> str:
        root = Path(self._tempdir.name)
        for relative_path, contents in self._files.items():
            path = root / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="utf-8")

        handler = partial(_QuietRequestHandler, directory=self._tempdir.name)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}/"
        return self.base_url

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._tempdir.cleanup()


class MissionRecorder:
    def __init__(self) -> None:
        self.fallback_depth_max = 0
        self.recovery_count = 0
        self.operator_intervention_count = 0
        self.selected_result: str | None = None
        self.selector_strategies: list[str] = []
        self.stop_condition_status: str | None = None
        self.stop_condition_reason: str | None = None

    def record_resolution(self, resolution: ActionResolution) -> None:
        self.fallback_depth_max = max(self.fallback_depth_max, resolution.fallback_depth)
        if resolution.strategy and resolution.strategy not in self.selector_strategies:
            self.selector_strategies.append(resolution.strategy)
        if resolution.selected_result is not None:
            self.selected_result = resolution.selected_result

    def record_completion(self, evaluation: StopConditionEvaluation) -> None:
        self.stop_condition_status = evaluation.status
        self.stop_condition_reason = evaluation.reason

    async def log(self, level: str, message: str, metadata: dict[str, Any] | None = None) -> None:
        del level, message
        if metadata is None:
            return
        if metadata.get("event") == "recovery" and metadata.get("status") == "attempting":
            self.recovery_count += 1
        if metadata.get("event") == "intervention":
            self.operator_intervention_count += 1


def build_canonical_missions() -> list[CanonicalMission]:
    return [
        CanonicalMission(
            mission_id="explorer-autocomplete",
            title="Explorer search and autocomplete result selection",
            category="explorer_search",
            start_path="explorer/",
            goal=f"Search for {MISSION_ADDRESS} on mainnet and open the account page.",
            stop_condition=f"Stop when the account {MISSION_ADDRESS} is visible.",
            expectation=MissionExpectation(
                final_url_suffix=f"/explorer/account/{MISSION_ADDRESS}/",
                selected_result=MISSION_ADDRESS,
                strategy_substring="autocomplete",
            ),
            executor=_execute_explorer_autocomplete_mission,
        ),
        CanonicalMission(
            mission_id="login-modal-recovery",
            title="Delayed login modal recovered without operator help",
            category="login_modal",
            start_path="login/",
            goal="Sign in with Google and reach the authenticated dashboard.",
            stop_condition="Stop when the authenticated dashboard is visible.",
            expectation=MissionExpectation(
                final_url_suffix="/login/dashboard/",
                min_recovery_count=1,
            ),
            executor=_execute_login_modal_recovery_mission,
        ),
        CanonicalMission(
            mission_id="disclosure-first-link-popup",
            title="Expandable disclosure, first-link navigation, and popup handoff",
            category="external_navigation",
            start_path="video/",
            goal="Expand the description, open the first link, and follow the Spotify popup.",
            stop_condition="Stop when Lofi Girl on Spotify is visible.",
            expectation=MissionExpectation(
                final_url_suffix="/video/spotify.html",
                strategy_substring="popup",
            ),
            executor=_execute_disclosure_popup_mission,
        ),
    ]


def build_fixture_files() -> dict[str, str]:
    return {
        "index.html": ROOT_INDEX_HTML,
        "explorer/index.html": EXPLORER_INDEX_HTML,
        f"explorer/account/{MISSION_ADDRESS}/index.html": EXPLORER_RESULT_HTML,
        "login/index.html": LOGIN_INDEX_HTML,
        "login/dashboard/index.html": LOGIN_DASHBOARD_HTML,
        "video/index.html": VIDEO_INDEX_HTML,
        "video/music/index.html": MUSIC_HUB_HTML,
        "video/spotify.html": SPOTIFY_TARGET_HTML,
    }


async def _execute_explorer_autocomplete_mission(
    runner: PlaywrightPlanRunner,
    recorder: MissionRecorder,
    base_url: str,
    mission: CanonicalMission,
) -> StopConditionEvaluation:
    await runner.page.goto(urljoin(base_url, mission.start_path), wait_until="domcontentloaded")
    resolution = await runner._type_target("Search anything on Sui", MISSION_ADDRESS)
    recorder.record_resolution(resolution)
    evaluation = await runner.evaluate_completion(goal=mission.goal, stop_condition=mission.stop_condition)
    recorder.record_completion(evaluation)
    return evaluation


async def _execute_login_modal_recovery_mission(
    runner: PlaywrightPlanRunner,
    recorder: MissionRecorder,
    base_url: str,
    mission: CanonicalMission,
) -> StopConditionEvaluation:
    await runner.page.goto(urljoin(base_url, mission.start_path), wait_until="domcontentloaded")
    engine = StructuredRecoveryEngine(runner)
    outcome = await engine.attempt(
        goal=mission.goal,
        stop_condition=mission.stop_condition,
        decision=AgentDecision(
            action="click",
            target="Continue with Google",
            reason="Open the Google sign-in entrypoint.",
        ),
        error=ValueError("Could not click target: Continue with Google"),
        log=recorder.log,
        recovery_attempt=1,
    )
    if not outcome.recovered:
        raise RuntimeError(outcome.reason or "Structured recovery did not recover the login modal flow.")

    await runner.page.wait_for_timeout(350)
    resolution = await runner._click_target("Continue with Google")
    recorder.record_resolution(resolution)
    evaluation = await runner.evaluate_completion(goal=mission.goal, stop_condition=mission.stop_condition)
    recorder.record_completion(evaluation)
    return evaluation


async def _execute_disclosure_popup_mission(
    runner: PlaywrightPlanRunner,
    recorder: MissionRecorder,
    base_url: str,
    mission: CanonicalMission,
) -> StopConditionEvaluation:
    await runner.page.goto(urljoin(base_url, mission.start_path), wait_until="domcontentloaded")

    reveal = await runner._click_target("Show more")
    recorder.record_resolution(reveal)
    await runner.page.wait_for_timeout(250)

    page_context = await runner.describe_current_page()
    first_link = _first_visible_link_label(page_context)
    if first_link is None:
        raise RuntimeError("The disclosure mission did not reveal any visible links.")

    first_link_resolution = await runner._click_target(first_link)
    recorder.record_resolution(first_link_resolution)

    spotify = await runner._click_target("Spotify")
    recorder.record_resolution(spotify)

    evaluation = await runner.evaluate_completion(goal=mission.goal, stop_condition=mission.stop_condition)
    recorder.record_completion(evaluation)
    return evaluation


def _first_visible_link_label(page_context: dict[str, Any]) -> str | None:
    links = page_context.get("links", [])
    if not isinstance(links, list):
        return None
    for item in links:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", "")).strip()
        href = str(item.get("href", "")).strip()
        if label:
            return label
        if href:
            return href
    return None


async def _run_single_mission(
    mission: CanonicalMission,
    *,
    base_url: str,
) -> MissionResult:
    start_url = urljoin(base_url, mission.start_path)
    runner = PlaywrightPlanRunner(site_url=start_url, screenshot_interval_seconds=0)
    recorder = MissionRecorder()
    started_at = perf_counter()
    failure: str | None = None
    final_url = ""
    try:
        await runner.start()
        evaluation = await mission.executor(runner, recorder, base_url, mission)
        if not evaluation.matched:
            raise RuntimeError(
                f"Stop condition was not satisfied: {evaluation.status} ({evaluation.reason})."
            )
    except Exception as exc:  # noqa: BLE001
        failure = str(exc)
    finally:
        if runner.page is not None and not runner.page.is_closed():
            final_url = runner.page.url
        duration_ms = max(0, int((perf_counter() - started_at) * 1000))
        await runner.stop()

    passed = failure is None
    result = MissionResult(
        mission_id=mission.mission_id,
        title=mission.title,
        category=mission.category,
        passed=passed,
        duration_ms=duration_ms,
        fallback_depth_max=recorder.fallback_depth_max,
        recovery_count=recorder.recovery_count,
        operator_intervention_count=recorder.operator_intervention_count,
        final_url=final_url,
        stop_condition_status=recorder.stop_condition_status,
        stop_condition_reason=recorder.stop_condition_reason,
        selector_strategies=recorder.selector_strategies,
        selected_result=recorder.selected_result,
        failure=failure,
    )
    return _apply_expectations(result, mission.expectation)


def _apply_expectations(result: MissionResult, expectation: MissionExpectation) -> MissionResult:
    if not result.passed:
        return result

    if not result.final_url.endswith(expectation.final_url_suffix):
        result.passed = False
        result.failure = (
            f"Final URL {result.final_url!r} did not end with {expectation.final_url_suffix!r}."
        )
        return result

    if expectation.selected_result is not None and result.selected_result != expectation.selected_result:
        result.passed = False
        result.failure = (
            f"Selected result {result.selected_result!r} did not match {expectation.selected_result!r}."
        )
        return result

    if result.recovery_count < expectation.min_recovery_count:
        result.passed = False
        result.failure = (
            f"Recovery count {result.recovery_count} did not reach the minimum {expectation.min_recovery_count}."
        )
        return result

    if result.operator_intervention_count > expectation.max_operator_interventions:
        result.passed = False
        result.failure = (
            f"Operator interventions {result.operator_intervention_count} exceeded "
            f"{expectation.max_operator_interventions}."
        )
        return result

    if expectation.strategy_substring is not None and not any(
        expectation.strategy_substring in strategy for strategy in result.selector_strategies
    ):
        result.passed = False
        result.failure = (
            f"No selector strategy contained {expectation.strategy_substring!r}: "
            f"{result.selector_strategies!r}."
        )
        return result

    return result


def _build_summary(results: list[MissionResult]) -> ReliabilitySummary:
    total_missions = len(results)
    passed_missions = sum(1 for result in results if result.passed)
    failed_missions = total_missions - passed_missions
    total_duration_ms = sum(result.duration_ms for result in results)
    total_recovery_count = sum(result.recovery_count for result in results)
    total_operator_interventions = sum(result.operator_intervention_count for result in results)
    max_fallback_depth = max((result.fallback_depth_max for result in results), default=0)
    success_rate = (passed_missions / total_missions) if total_missions else 0.0
    avg_duration_ms = (total_duration_ms / total_missions) if total_missions else 0.0
    return ReliabilitySummary(
        total_missions=total_missions,
        passed_missions=passed_missions,
        failed_missions=failed_missions,
        success_rate=success_rate,
        total_duration_ms=total_duration_ms,
        avg_duration_ms=avg_duration_ms,
        max_fallback_depth=max_fallback_depth,
        total_recovery_count=total_recovery_count,
        total_operator_interventions=total_operator_interventions,
    )


def evaluate_gate(
    results: list[MissionResult],
    *,
    thresholds: ReliabilityThresholds,
) -> ReliabilityGateResult:
    failures: list[str] = []
    summary = _build_summary(results)

    if summary.success_rate < thresholds.min_success_rate:
        failures.append(
            f"Success rate {summary.success_rate:.2%} fell below {thresholds.min_success_rate:.2%}."
        )

    if summary.max_fallback_depth > thresholds.max_fallback_depth:
        failures.append(
            f"Max fallback depth {summary.max_fallback_depth} exceeded {thresholds.max_fallback_depth}."
        )

    if summary.total_operator_interventions > thresholds.max_operator_interventions:
        failures.append(
            f"Operator interventions {summary.total_operator_interventions} exceeded "
            f"{thresholds.max_operator_interventions}."
        )

    for result in results:
        if not result.passed:
            failures.append(f"{result.mission_id} failed: {result.failure or 'Mission did not pass.'}")
        if result.duration_ms > thresholds.max_duration_ms:
            failures.append(
                f"{result.mission_id} took {result.duration_ms}ms which exceeded {thresholds.max_duration_ms}ms."
            )

    return ReliabilityGateResult(
        passed=not failures,
        thresholds={
            "max_duration_ms": thresholds.max_duration_ms,
            "max_fallback_depth": thresholds.max_fallback_depth,
            "max_operator_interventions": thresholds.max_operator_interventions,
            "min_success_rate": thresholds.min_success_rate,
        },
        failures=failures,
    )


def build_scorecard(
    results: list[MissionResult],
    *,
    thresholds: ReliabilityThresholds,
) -> ReliabilityScorecard:
    return ReliabilityScorecard(
        generated_at=datetime.now(timezone.utc).isoformat(),
        harness_version="v1",
        summary=_build_summary(results),
        gate=evaluate_gate(results, thresholds=thresholds),
        missions=results,
    )


def write_scorecard_artifacts(scorecard: ReliabilityScorecard, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "scorecard.json"
    markdown_path = output_dir / "scorecard.md"
    json_path.write_text(json.dumps(asdict(scorecard), indent=2), encoding="utf-8")
    markdown_path.write_text(render_scorecard_markdown(scorecard), encoding="utf-8")
    return json_path, markdown_path


def render_scorecard_markdown(scorecard: ReliabilityScorecard) -> str:
    summary = scorecard.summary
    lines = [
        "# QA Agent Reliability Scorecard",
        "",
        f"- Generated: `{scorecard.generated_at}`",
        f"- Harness version: `{scorecard.harness_version}`",
        f"- Gate: `{'PASS' if scorecard.gate.passed else 'FAIL'}`",
        f"- Success rate: `{summary.success_rate:.0%}`",
        f"- Avg duration: `{summary.avg_duration_ms:.0f}ms`",
        f"- Max fallback depth: `{summary.max_fallback_depth}`",
        f"- Total recoveries: `{summary.total_recovery_count}`",
        f"- Operator interventions: `{summary.total_operator_interventions}`",
        "",
        "| Mission | Result | Duration | Fallback | Recoveries | Operators | Final URL |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for mission in scorecard.missions:
        lines.append(
            "| "
            f"{mission.mission_id} | "
            f"{'PASS' if mission.passed else 'FAIL'} | "
            f"{mission.duration_ms}ms | "
            f"{mission.fallback_depth_max} | "
            f"{mission.recovery_count} | "
            f"{mission.operator_intervention_count} | "
            f"`{mission.final_url}` |"
        )

    if scorecard.gate.failures:
        lines.extend(["", "## Gate Failures", ""])
        for failure in scorecard.gate.failures:
            lines.append(f"- {failure}")

    return "\n".join(lines) + "\n"


async def run_regression_harness(
    *,
    output_dir: Path | None = None,
    thresholds: ReliabilityThresholds | None = None,
) -> ReliabilityScorecard:
    applied_thresholds = thresholds or DEFAULT_THRESHOLDS
    missions = build_canonical_missions()
    server = FixtureSiteServer(build_fixture_files())
    server.start()
    try:
        results = [await _run_single_mission(mission, base_url=server.base_url) for mission in missions]
    finally:
        server.close()

    scorecard = build_scorecard(results, thresholds=applied_thresholds)
    if output_dir is not None:
        write_scorecard_artifacts(scorecard, output_dir)
    return scorecard


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Sentinel QA regression harness against canonical local mission fixtures."
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory where scorecard.json and scorecard.md will be written.",
    )
    parser.add_argument(
        "--max-duration-ms",
        type=int,
        default=DEFAULT_THRESHOLDS.max_duration_ms,
        help="Fail the gate if any mission exceeds this duration.",
    )
    parser.add_argument(
        "--max-fallback-depth",
        type=int,
        default=DEFAULT_THRESHOLDS.max_fallback_depth,
        help="Fail the gate if max fallback depth exceeds this threshold.",
    )
    parser.add_argument(
        "--max-operator-interventions",
        type=int,
        default=DEFAULT_THRESHOLDS.max_operator_interventions,
        help="Fail the gate if operator interventions exceed this threshold.",
    )
    parser.add_argument(
        "--min-success-rate",
        type=float,
        default=DEFAULT_THRESHOLDS.min_success_rate,
        help="Fail the gate if overall success rate falls below this fraction.",
    )
    return parser.parse_args()


async def _async_main() -> int:
    args = _parse_args()
    thresholds = ReliabilityThresholds(
        max_duration_ms=args.max_duration_ms,
        max_fallback_depth=args.max_fallback_depth,
        max_operator_interventions=args.max_operator_interventions,
        min_success_rate=args.min_success_rate,
    )
    output_dir = Path(args.output_dir)
    scorecard = await run_regression_harness(output_dir=output_dir, thresholds=thresholds)
    print(render_scorecard_markdown(scorecard))
    print(f"JSON: {output_dir / 'scorecard.json'}")
    print(f"Markdown: {output_dir / 'scorecard.md'}")
    return 0 if scorecard.gate.passed else 1


def main() -> None:
    raise SystemExit(asyncio.run(_async_main()))


ROOT_INDEX_HTML = """<!doctype html>
<html lang="en">
  <body>
    <ul>
      <li><a href="/explorer/">Explorer fixture</a></li>
      <li><a href="/login/">Login fixture</a></li>
      <li><a href="/video/">Video fixture</a></li>
    </ul>
  </body>
</html>
"""


EXPLORER_INDEX_HTML = f"""<!doctype html>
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
    <p>
      Search the local explorer fixture to validate delayed search surfaces, autocomplete results,
      and account-page navigation without leaving the deterministic harness.
    </p>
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
        <a id="account-result" role="option" href="/explorer/account/{MISSION_ADDRESS}/">{MISSION_ADDRESS}</a>
      </div>
    </section>
    <script>
      const address = "{MISSION_ADDRESS}".toLowerCase();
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


EXPLORER_RESULT_HTML = f"""<!doctype html>
<html lang="en">
  <head>
    <title>Account {MISSION_ADDRESS}</title>
  </head>
  <body>
    <h1>{MISSION_ADDRESS}</h1>
  </body>
</html>
"""


LOGIN_INDEX_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Delayed Login Fixture</title>
    <style>
      body {
        font-family: sans-serif;
        padding: 24px;
      }
      #auth-modal[hidden] {
        display: none;
      }
      #auth-modal {
        margin-top: 18px;
        padding: 18px;
        border: 1px solid #d0d7de;
        border-radius: 14px;
        max-width: 420px;
      }
    </style>
  </head>
  <body>
    <h1>Sign in to continue</h1>
    <p>This fixture delays the auth provider modal so structured recovery can activate it first.</p>
    <button id="sign-in" aria-label="Sign in">Sign in</button>
    <section id="auth-modal" hidden role="dialog" aria-modal="true" aria-label="Sign in">
      <p>Choose a login provider.</p>
      <button id="google-login" aria-label="Continue with Google">Continue with Google</button>
    </section>
    <script>
      const signIn = document.getElementById("sign-in");
      const modal = document.getElementById("auth-modal");
      const google = document.getElementById("google-login");
      signIn.addEventListener("click", () => {
        window.setTimeout(() => {
          modal.hidden = false;
        }, 220);
      });
      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          modal.hidden = true;
        }
      });
      google.addEventListener("click", () => {
        window.location.assign("/login/dashboard/");
      });
    </script>
  </body>
</html>
"""


LOGIN_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Authenticated Dashboard</title>
  </head>
  <body>
    <h1>Authenticated dashboard</h1>
    <p>The account area is ready.</p>
  </body>
</html>
"""


VIDEO_INDEX_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Video Disclosure Fixture</title>
    <style>
      body {
        font-family: sans-serif;
        padding: 24px;
      }
      #description[hidden] {
        display: none;
      }
      #description {
        margin-top: 16px;
      }
      #description a {
        display: block;
        margin-top: 8px;
      }
    </style>
  </head>
  <body>
    <h1>Lofi stream fixture</h1>
    <p>This fixture reveals external links after a disclosure click and then opens Spotify in a popup.</p>
    <button id="show-more" aria-label="Show more">Show more</button>
    <section id="description" hidden>
      <p>Useful links</p>
      <a href="/video/music/">Music hub</a>
      <a href="/video/archive/">Archive</a>
    </section>
    <script>
      const button = document.getElementById("show-more");
      const description = document.getElementById("description");
      button.addEventListener("click", () => {
        window.setTimeout(() => {
          description.hidden = false;
        }, 180);
      });
    </script>
  </body>
</html>
"""


MUSIC_HUB_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Lofi Girl Music Hub</title>
  </head>
  <body>
    <h1>Lofi Girl music hub</h1>
    <p>This landing page exposes a target-blank Spotify link for popup handoff coverage.</p>
    <a href="/video/spotify.html" target="_blank" rel="noopener noreferrer">Spotify</a>
  </body>
</html>
"""


SPOTIFY_TARGET_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Lofi Girl on Spotify</title>
  </head>
  <body>
    <h1>Lofi Girl on Spotify</h1>
    <p>The popup target confirms the runner promoted the new tab and completed the navigation.</p>
  </body>
</html>
"""


if __name__ == "__main__":
    main()
