from __future__ import annotations

import json
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend.agents.discovery_agent import discover_site, store_discovery_artifacts
from backend.browser.affordance_extractor import summarize_affordances
from backend.browser.playwright_runner import PlaywrightPlanRunner


TEST_PAGE_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>Affordance Fixture</title>
    <style>
      body { font-family: sans-serif; padding: 24px; }
      .search-trigger {
        cursor: pointer;
        border: 1px solid #d0d0d0;
        border-radius: 999px;
        padding: 12px 16px;
        max-width: 420px;
      }
      .decorative-card {
        border: 1px solid #eee;
        padding: 12px;
        margin-top: 18px;
      }
      .overlay {
        position: fixed;
        inset: 24px auto auto 24px;
        width: 520px;
        background: white;
        border: 1px solid #111;
        box-shadow: 0 12px 40px rgba(0, 0, 0, 0.15);
        padding: 18px;
      }
      .result-row {
        cursor: pointer;
        margin-top: 12px;
        padding: 10px 12px;
        border-radius: 10px;
        background: #f5f5f5;
      }
    </style>
  </head>
  <body>
    <h1>Suiscan-style Search</h1>
    <div id="search-launcher" class="search-trigger" tabindex="0">
      Search by Address / Object / Txn ID
    </div>
    <div class="decorative-card">Latest network stats</div>
    <script>
      const openOverlay = () => {
        if (document.getElementById("search-overlay")) {
          return;
        }
        window.setTimeout(() => {
          if (document.getElementById("search-overlay")) {
            return;
          }
          const overlay = document.createElement("div");
          overlay.id = "search-overlay";
          overlay.className = "overlay";
          overlay.setAttribute("role", "dialog");
          overlay.setAttribute("aria-label", "Search dialog");
          overlay.innerHTML = `
            <label for="search-input">Search</label>
            <input id="search-input" placeholder="Search by Address / Object / Txn ID" autocomplete="off" />
            <div role="listbox" aria-label="Search results">
              <div role="option" class="result-row">0xdde1086c98c6023db8e3d8267992e4c9aeba3d0271f6bac85dc2f6daa8301c77</div>
            </div>
          `;
          document.body.appendChild(overlay);
          document.getElementById("search-input")?.focus();
        }, 350);
      };

      document.getElementById("search-launcher").addEventListener("click", openOverlay);
      document.getElementById("search-launcher").addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          openOverlay();
        }
      });

      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          document.getElementById("search-overlay")?.remove();
        }
      });
    </script>
  </body>
</html>
"""

DRAWER_PAGE_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>Drawer Fixture</title>
    <style>
      body { font-family: sans-serif; padding: 24px; }
      .messages-drawer {
        position: fixed;
        top: 32px;
        right: 24px;
        width: 420px;
        height: 620px;
        padding: 18px;
        background: white;
        box-shadow: 0 18px 48px rgba(0, 0, 0, 0.22);
        border-radius: 18px;
        z-index: 48;
      }
      .drawer-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 16px;
      }
      .drawer-body {
        border-top: 1px solid #d8d8d8;
        padding-top: 16px;
      }
    </style>
  </head>
  <body>
    <main>
      <h1>Dashboard</h1>
      <button id="launch-questionnaire">Launch Applicant Questionnaire</button>
    </main>
    <aside class="messages-drawer" aria-label="Messages drawer">
      <div class="drawer-header">
        <h2>Messages</h2>
        <button aria-label="Close messages">Close</button>
      </div>
      <div class="drawer-body">
        <input aria-label="Search messages" placeholder="Search" />
        <p>United States Coast Guard</p>
      </div>
    </aside>
  </body>
</html>
"""


class _QuietRequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return None


class _LocalHtmlSite:
    def __init__(self, html: str) -> None:
        self._html = html
        self._tempdir = tempfile.TemporaryDirectory()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    def start(self) -> str:
        root = Path(self._tempdir.name)
        (root / "index.html").write_text(self._html, encoding="utf-8")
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


class AffordanceScoringTests(unittest.TestCase):
    def test_search_trigger_ranks_above_generic_container(self) -> None:
        affordances = summarize_affordances(
            [
                {
                    "kind": "click",
                    "selector": "div.decorative-card",
                    "label": "Latest network stats",
                    "tag": "div",
                    "role": "",
                    "cursor_pointer": False,
                    "onclick": False,
                    "tab_index": -1,
                    "search_like": False,
                    "result_like": False,
                },
                {
                    "kind": "click",
                    "selector": "#search-launcher",
                    "label": "Search by Address / Object / Txn ID",
                    "tag": "div",
                    "role": "",
                    "cursor_pointer": True,
                    "onclick": True,
                    "tab_index": 0,
                    "search_like": True,
                    "result_like": False,
                },
            ],
            limit=4,
        )

        self.assertGreaterEqual(len(affordances), 1)
        self.assertEqual(affordances[0].selector, "#search-launcher")
        self.assertIn("search_keyword", affordances[0].signals)


class DiscoveryAffordanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._site = _LocalHtmlSite(TEST_PAGE_HTML)
        self.site_url = self._site.start()

    def tearDown(self) -> None:
        self._site.close()

    def test_discovery_persists_dynamic_affordances(self) -> None:
        result = discover_site(self.site_url, max_pages=1)

        self.assertEqual(result.total_affordances, len(result.pages[0].affordances))
        self.assertTrue(any("Search launcher" in affordance.description for affordance in result.pages[0].affordances))
        self.assertTrue(
            any(
                affordance.source == "dynamic"
                and affordance.type == "input"
                and affordance.trigger_label == "Search by Address / Object / Txn ID"
                for affordance in result.pages[0].affordances
            )
        )
        self.assertTrue(result.pages[0].overlay_states)

        with tempfile.TemporaryDirectory() as tempdir:
            artifact_dir = store_discovery_artifacts(result, output_root=Path(tempdir))
            raw_payload = json.loads((artifact_dir / "raw_discovery.json").read_text(encoding="utf-8"))
            affordances_markdown = (artifact_dir / "affordances.md").read_text(encoding="utf-8")
            summary_markdown = (artifact_dir / "discovery_summary.md").read_text(encoding="utf-8")

        self.assertIn("affordances", raw_payload["pages"][0])
        self.assertIn("Search by Address / Object / Txn ID", affordances_markdown)
        self.assertIn("Affordances captured", summary_markdown)


class RunnerAffordanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._site = _LocalHtmlSite(TEST_PAGE_HTML)
        self.site_url = self._site.start()

    async def asyncTearDown(self) -> None:
        self._site.close()

    async def test_describe_current_page_reports_dynamic_search_affordances(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            page_context = await runner.describe_current_page()
        finally:
            await runner.stop()

        self.assertIn("affordances", page_context)
        self.assertIn("overlay_states", page_context)
        self.assertTrue(
            any(
                affordance["source"] == "dynamic"
                and affordance["type"] == "input"
                and affordance["trigger_label"] == "Search by Address / Object / Txn ID"
                for affordance in page_context["affordances"]
            )
        )
        self.assertTrue(page_context["overlay_states"])

    async def test_describe_current_page_reports_active_overlays_when_dialog_is_already_open(self) -> None:
        runner = PlaywrightPlanRunner(site_url=self.site_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(self.site_url, wait_until="domcontentloaded")
            await runner.page.locator("#search-launcher").click()
            await runner.page.wait_for_timeout(450)
            page_context = await runner.describe_current_page()
        finally:
            await runner.stop()

        self.assertIn("active_overlays", page_context)
        self.assertTrue(page_context["active_overlays"])
        self.assertTrue(
            any(
                overlay["role"] == "dialog" and "Search dialog" in overlay["label"]
                for overlay in page_context["active_overlays"]
            )
        )

    async def test_describe_current_page_detects_fixed_messages_drawer_without_dialog_role(self) -> None:
        site = _LocalHtmlSite(DRAWER_PAGE_HTML)
        drawer_url = site.start()
        runner = PlaywrightPlanRunner(site_url=drawer_url, screenshot_interval_seconds=0)
        await runner.start()
        try:
            await runner.page.goto(drawer_url, wait_until="domcontentloaded")
            page_context = await runner.describe_current_page()
        finally:
            await runner.stop()
            site.close()

        self.assertIn("active_overlays", page_context)
        self.assertTrue(page_context["active_overlays"])
        self.assertTrue(
            any("Messages drawer" in overlay["label"] for overlay in page_context["active_overlays"])
        )
        self.assertTrue(
            any(
                affordance["label"] == "Close messages"
                and "overlay_child" in affordance["signals"]
                for affordance in page_context["affordances"]
            )
        )


if __name__ == "__main__":
    unittest.main()
