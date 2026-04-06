from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from backend.agents.site_map_generator import write_site_map_markdown
from backend.config import get_settings
from backend.browser.affordance_extractor import (
    AFFORDANCE_SCAN_SCRIPT,
    AffordanceSummary,
    OverlayStateSummary,
    merge_affordances,
    raw_candidate_identity,
    raw_candidates_without_known,
    select_probe_candidates,
    summarize_affordances,
    summarize_overlay_state,
)


@dataclass(slots=True)
class FieldSummary:
    name: str | None
    type: str
    placeholder: str | None


@dataclass(slots=True)
class FormSummary:
    action: str | None
    method: str | None
    fields: list[FieldSummary] = field(default_factory=list)


@dataclass(slots=True)
class LinkSummary:
    label: str
    href: str


@dataclass(slots=True)
class PageDiscovery:
    url: str
    title: str
    headings: list[str]
    links: list[LinkSummary]
    buttons: list[str]
    forms: list[FormSummary]
    affordances: list[AffordanceSummary] = field(default_factory=list)
    overlay_states: list[OverlayStateSummary] = field(default_factory=list)


@dataclass(slots=True)
class SiteDiscoveryResult:
    site_url: str
    hostname: str
    discovered_at: str
    pages: list[PageDiscovery]

    @property
    def total_links(self) -> int:
        return sum(len(page.links) for page in self.pages)

    @property
    def total_forms(self) -> int:
        return sum(len(page.forms) for page in self.pages)

    @property
    def total_buttons(self) -> int:
        return sum(len(page.buttons) for page in self.pages)

    @property
    def total_affordances(self) -> int:
        return sum(len(page.affordances) for page in self.pages)


def discover_site(site_url: str, *, max_pages: int = 4) -> SiteDiscoveryResult:
    parsed_site = urlparse(site_url)
    hostname = parsed_site.netloc or parsed_site.path
    pages: list[PageDiscovery] = []
    visited: set[str] = set()
    queue: list[str] = [site_url]

    channel = (get_settings().browser_channel or "").strip().lower()
    launch_options: dict[str, object] = {"headless": True}
    if channel and channel not in {"default", "bundled", "headless_shell", "headless-shell"}:
        launch_options["channel"] = channel

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**launch_options)
        context = browser.new_context(viewport={"width": 1440, "height": 960})

        try:
            while queue and len(pages) < max_pages:
                target = queue.pop(0)
                if target in visited:
                    continue

                page = context.new_page()
                try:
                    page.goto(target, wait_until="domcontentloaded", timeout=20_000)
                    page.wait_for_timeout(400)
                except PlaywrightError:
                    page.close()
                    visited.add(target)
                    continue

                visited.add(page.url)
                affordances, overlay_states = _collect_affordances(page)
                page_summary = PageDiscovery(
                    url=page.url,
                    title=page.title().strip() or page.url,
                    headings=_collect_texts(page.locator("h1, h2"), limit=6),
                    links=_collect_links(page, hostname),
                    buttons=_collect_buttons(page),
                    forms=_collect_forms(page),
                    affordances=affordances,
                    overlay_states=overlay_states,
                )
                pages.append(page_summary)

                for link in page_summary.links:
                    if link.href not in visited and link.href not in queue:
                        queue.append(link.href)
                        if len(queue) + len(pages) >= max_pages * 2:
                            break

                page.close()
        finally:
            context.close()
            browser.close()

    return SiteDiscoveryResult(
        site_url=site_url,
        hostname=hostname,
        discovered_at=datetime.now(timezone.utc).isoformat(),
        pages=pages,
    )


def store_discovery_artifacts(
    result: SiteDiscoveryResult,
    *,
    output_root: Path,
) -> Path:
    site_dir = output_root / sanitize_site_dir_name(result.hostname)
    site_dir.mkdir(parents=True, exist_ok=True)

    raw_path = site_dir / "raw_discovery.json"
    raw_path.write_text(
        json.dumps(asdict(result), indent=2),
        encoding="utf-8",
    )

    summary_path = site_dir / "discovery_summary.md"
    summary_path.write_text(render_summary_markdown(result), encoding="utf-8")
    write_site_map_markdown(result, site_dir)
    return site_dir


def render_summary_markdown(result: SiteDiscoveryResult) -> str:
    lines = [
        f"# Discovery Summary: {result.hostname}",
        "",
        f"- Source URL: {result.site_url}",
        f"- Pages visited: {len(result.pages)}",
        f"- Links captured: {result.total_links}",
        f"- Forms captured: {result.total_forms}",
        f"- Buttons captured: {result.total_buttons}",
        f"- Affordances captured: {result.total_affordances}",
        f"- Discovered at: {result.discovered_at}",
        "",
    ]

    for page in result.pages:
        lines.extend(
            [
                f"## {page.title}",
                "",
                f"- URL: {page.url}",
                f"- Headings: {', '.join(page.headings) if page.headings else 'None found'}",
                f"- Buttons: {', '.join(page.buttons[:6]) if page.buttons else 'None found'}",
                (
                    "- Affordances: "
                    + ", ".join(
                        f"{affordance.label} ({affordance.confidence:.2f})"
                        for affordance in page.affordances[:6]
                    )
                    if page.affordances
                    else "- Affordances: None found"
                ),
                "",
                "### Internal Links",
            ]
        )
        if page.links:
            lines.extend([f"- {link.label or link.href}: {link.href}" for link in page.links[:8]])
        else:
            lines.append("- None found")

        lines.append("")
        lines.append("### Forms")
        if page.forms:
            for form in page.forms:
                field_bits = [field.name or field.type for field in form.fields[:6]]
                lines.append(
                    f"- action={form.action or 'n/a'} method={form.method or 'get'} fields={', '.join(field_bits) if field_bits else 'none'}"
                )
        else:
            lines.append("- None found")
        lines.append("")

        lines.append("### Overlay States")
        if page.overlay_states:
            for overlay in page.overlay_states:
                lines.append(
                    f"- {overlay.trigger_label} revealed {len(overlay.new_input_selectors)} inputs after {overlay.wait_ms}ms"
                )
        else:
            lines.append("- None found")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def sanitize_site_dir_name(hostname: str) -> str:
    return "".join(char if char.isalnum() or char in {".", "-"} else "-" for char in hostname)


def _collect_texts(locator, *, limit: int) -> list[str]:
    items: list[str] = []
    count = min(locator.count(), limit)
    for index in range(count):
        value = (locator.nth(index).inner_text() or "").strip()
        if value and value not in items:
            items.append(" ".join(value.split()))
    return items


def _collect_links(page, hostname: str) -> list[LinkSummary]:
    locator = page.locator("a[href]")
    links: list[LinkSummary] = []
    seen: set[str] = set()
    count = min(locator.count(), 18)

    for index in range(count):
        node = locator.nth(index)
        href = node.get_attribute("href")
        if not href:
            continue
        href = href.strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        absolute = urljoin(page.url, href)
        parsed = urlparse(absolute)
        if parsed.netloc and parsed.netloc != hostname:
            continue
        if absolute in seen:
            continue

        label = " ".join((node.inner_text() or "").split()) or parsed.path or absolute
        links.append(LinkSummary(label=label, href=absolute))
        seen.add(absolute)

    return links


def _collect_buttons(page) -> list[str]:
    locator = page.locator("button, input[type='submit'], [role='button']")
    buttons: list[str] = []
    count = min(locator.count(), 16)

    for index in range(count):
        node = locator.nth(index)
        label = (
            node.get_attribute("aria-label")
            or node.get_attribute("value")
            or node.inner_text()
            or ""
        )
        label = " ".join(label.split())
        if label and label not in buttons:
            buttons.append(label)

    return buttons


def _collect_forms(page) -> list[FormSummary]:
    forms: list[FormSummary] = []
    locator = page.locator("form")
    count = min(locator.count(), 8)

    for index in range(count):
        form = locator.nth(index)
        field_locator = form.locator("input, textarea, select")
        fields: list[FieldSummary] = []
        field_count = min(field_locator.count(), 10)
        for field_index in range(field_count):
            field = field_locator.nth(field_index)
            fields.append(
                FieldSummary(
                    name=field.get_attribute("name"),
                    type=field.get_attribute("type") or field.evaluate("el => el.tagName.toLowerCase()"),
                    placeholder=field.get_attribute("placeholder"),
                )
            )

        forms.append(
            FormSummary(
                action=form.get_attribute("action"),
                method=form.get_attribute("method"),
                fields=fields,
            )
        )

    return forms


def _collect_affordances(page) -> tuple[list[AffordanceSummary], list[OverlayStateSummary]]:
    baseline_payload = _scan_affordance_payload(page)
    baseline_affordances = summarize_affordances(
        baseline_payload.get("candidates"),
        limit=12,
    )
    if any(
        affordance.type == "input" and "search_keyword" in affordance.signals
        for affordance in baseline_affordances
    ):
        return baseline_affordances, []

    dynamic_affordances, overlay_states = _probe_dynamic_affordances(
        page,
        baseline_payload=baseline_payload,
        affordances=baseline_affordances,
        limit=12,
    )
    return (
        merge_affordances(baseline_affordances, dynamic_affordances, limit=12),
        overlay_states,
    )


def _probe_dynamic_affordances(
    page,
    *,
    baseline_payload: dict[str, object],
    affordances: list[AffordanceSummary],
    limit: int,
) -> tuple[list[AffordanceSummary], list[OverlayStateSummary]]:
    baseline_keys = {
        raw_candidate_identity(candidate)
        for candidate in baseline_payload.get("candidates", [])
    }
    starting_url = page.url.rstrip("/")
    dynamic_affordances: list[AffordanceSummary] = []
    overlay_states: list[OverlayStateSummary] = []
    wait_ms = 700

    for affordance in select_probe_candidates(affordances):
        locator = page.locator(affordance.selector)
        try:
            if locator.count() == 0:
                continue

            candidate = locator.first
            if not candidate.is_visible():
                continue
            if candidate.is_disabled():
                continue

            candidate.scroll_into_view_if_needed()
            candidate.click(timeout=1_500)
            page.wait_for_timeout(wait_ms)

            if page.url.rstrip("/") != starting_url:
                try:
                    page.go_back(wait_until="domcontentloaded")
                    page.wait_for_timeout(250)
                except PlaywrightError:
                    pass
                continue

            probed_payload = _scan_affordance_payload(page)
            revealed_candidates = raw_candidates_without_known(
                probed_payload.get("candidates"),
                baseline_keys,
            )
            revealed_affordances = summarize_affordances(
                revealed_candidates,
                limit=limit,
                source_override="dynamic",
                trigger=affordance,
            )
            if not revealed_affordances and not probed_payload.get("overlays"):
                continue

            dynamic_affordances = merge_affordances(
                dynamic_affordances,
                revealed_affordances,
                limit=limit,
            )
            overlay_state = summarize_overlay_state(
                trigger=affordance,
                revealed_affordances=revealed_affordances,
                raw_overlays=probed_payload.get("overlays"),
                wait_ms=wait_ms,
            )
            if overlay_state is not None:
                overlay_states.append(overlay_state)
        except PlaywrightError:
            continue
        finally:
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(150)
            except PlaywrightError:
                pass

    return dynamic_affordances, overlay_states


def _scan_affordance_payload(page) -> dict[str, object]:
    try:
        payload = page.evaluate(AFFORDANCE_SCAN_SCRIPT, {"candidateLimit": 180})
    except PlaywrightError:
        return {"candidates": [], "overlays": []}

    if not isinstance(payload, dict):
        return {"candidates": [], "overlays": []}
    return payload
