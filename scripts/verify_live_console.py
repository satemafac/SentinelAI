from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.db import SessionLocal
from backend.models import Run, RunLog, UserIntervention


def main() -> None:
    run_id: str | None = None

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto("http://127.0.0.1:3000/new-test", wait_until="domcontentloaded")
        page.locator("input[name=site_url]").fill("https://example.com")
        page.locator("textarea[name=goal]").fill(
            "Open the homepage, validate the site, and keep the live console easy to scan."
        )
        page.locator("input[name=stop_condition]").fill("Stop after the first validation step.")
        page.get_by_role("button", name="Start Test").click()
        page.wait_for_url(re.compile(r".*/run/[a-z0-9]+$"), timeout=30_000)
        run_id = page.url.rstrip("/").split("/")[-1]

        page.get_by_text("Live Browser").wait_for(timeout=10_000)
        page.wait_for_function(
            """
            () => {
              const img = document.querySelector('img[alt="Live browser stream"]');
              return Boolean(img) && img.naturalWidth > 0;
            }
            """,
            timeout=15_000,
        )
        page.get_by_text("Mission accepted. Starting browser session.").wait_for(timeout=15_000)
        page.get_by_role("button", name="Pause").click()
        page.get_by_text("Run paused.").wait_for(timeout=10_000)
        page.get_by_role("button", name="Resume").click()
        page.get_by_text("Run resumed.").wait_for(timeout=10_000)
        page.get_by_text("Step 1 completed.").wait_for(timeout=15_000)
        page.get_by_text("COMPLETED").wait_for(timeout=30_000)
        browser.close()

    if run_id is None:
        raise RuntimeError("Run ID was not captured from the live console URL.")

    run: Run | None = None
    logs: list[RunLog] = []
    interventions: list[UserIntervention] = []
    for _ in range(20):
        with SessionLocal() as session:
            run = session.get(Run, run_id)
            logs = session.scalars(
                select(RunLog).where(RunLog.run_id == run_id).order_by(RunLog.timestamp.asc())
            ).all()
            interventions = session.scalars(
                select(UserIntervention)
                .where(UserIntervention.run_id == run_id)
                .order_by(UserIntervention.timestamp.asc())
            ).all()
        if run is not None and run.status in {"completed", "failed", "stopped"}:
            break
        time.sleep(0.5)

    if run is None:
        raise RuntimeError(f"Run {run_id} was not found in the database.")

    print(run.status)
    print(len(logs) >= 6)
    print(len(interventions) >= 2)
    print([entry.command for entry in interventions])


if __name__ == "__main__":
    main()
