from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.agents.discovery_agent import PageDiscovery, SiteDiscoveryResult


def write_site_map_markdown(result: SiteDiscoveryResult, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    site_map_path = output_dir / "site_map.md"
    site_map_path.write_text(render_site_map(result), encoding="utf-8")

    forms_path = output_dir / "forms.md"
    forms_path.write_text(render_forms_map(result), encoding="utf-8")

    affordances_path = output_dir / "affordances.md"
    affordances_path.write_text(render_affordances_map(result), encoding="utf-8")

    for index, page in enumerate(result.pages, start=1):
        page_path = output_dir / f"{index:02d}-{slugify_page(page)}.md"
        page_path.write_text(render_page_map(page), encoding="utf-8")


def render_site_map(result: SiteDiscoveryResult) -> str:
    frontmatter = {
        "site_url": result.site_url,
        "hostname": result.hostname,
        "generated_at": result.discovered_at,
        "page_count": len(result.pages),
        "form_count": result.total_forms,
        "button_count": result.total_buttons,
        "affordance_count": result.total_affordances,
        "navigation_paths": _navigation_paths(result),
        "pages": [
            {
                "title": page.title,
                "url": page.url,
                "link_count": len(page.links),
                "form_count": len(page.forms),
                "button_count": len(page.buttons),
                "affordance_count": len(page.affordances),
            }
            for page in result.pages
        ],
    }

    lines = [_frontmatter(frontmatter), "# Site Map", ""]
    lines.append("## Key Pages")
    lines.append("")
    for page in result.pages:
        lines.extend(
            [
                f"- **{page.title}**",
                f"  URL: {page.url}",
                f"  Links: {len(page.links)}",
                f"  Forms: {len(page.forms)}",
                f"  Buttons: {len(page.buttons)}",
                f"  Affordances: {len(page.affordances)}",
            ]
        )
    lines.append("")
    lines.append("## Navigation Paths")
    lines.append("")
    for flow in _navigation_paths(result):
        lines.append(f"- {' -> '.join(flow)}")
    lines.append("")
    lines.append("## Affordances")
    lines.append("")
    affordance_lines = _affordance_summary_lines(result)
    lines.extend(affordance_lines or ["- No affordances discovered"])
    lines.append("")
    lines.append("## Forms")
    lines.append("")
    form_lines = _form_summary_lines(result)
    lines.extend(form_lines or ["- No forms discovered"])
    return "\n".join(lines).strip() + "\n"


def render_forms_map(result: SiteDiscoveryResult) -> str:
    frontmatter = {
        "site_url": result.site_url,
        "generated_at": result.discovered_at,
        "form_count": result.total_forms,
        "pages_with_forms": [page.url for page in result.pages if page.forms],
    }
    lines = [_frontmatter(frontmatter), "# Forms", ""]
    form_lines = _form_summary_lines(result)
    lines.extend(form_lines or ["No forms discovered."])
    return "\n".join(lines).strip() + "\n"


def render_affordances_map(result: SiteDiscoveryResult) -> str:
    frontmatter = {
        "site_url": result.site_url,
        "generated_at": result.discovered_at,
        "affordance_count": result.total_affordances,
        "pages_with_affordances": [page.url for page in result.pages if page.affordances],
    }
    lines = [_frontmatter(frontmatter), "# Affordances", ""]
    affordance_lines = _affordance_summary_lines(result)
    lines.extend(affordance_lines or ["No affordances discovered."])
    return "\n".join(lines).strip() + "\n"


def render_page_map(page: PageDiscovery) -> str:
    frontmatter = {
        "url": page.url,
        "title": page.title,
        "heading_count": len(page.headings),
        "link_count": len(page.links),
        "form_count": len(page.forms),
        "button_count": len(page.buttons),
        "affordance_count": len(page.affordances),
        "overlay_state_count": len(page.overlay_states),
        "key_elements": {
            "headings": page.headings[:6],
            "buttons": page.buttons[:8],
            "affordances": [affordance.label for affordance in page.affordances[:8]],
        },
    }
    lines = [_frontmatter(frontmatter), f"# {page.title}", ""]
    lines.append("## Headings")
    lines.append("")
    lines.extend([f"- {heading}" for heading in page.headings] or ["- None found"])
    lines.append("")
    lines.append("## Internal Links")
    lines.append("")
    lines.extend([f"- {link.label}: {link.href}" for link in page.links] or ["- None found"])
    lines.append("")
    lines.append("## Buttons")
    lines.append("")
    lines.extend([f"- {button}" for button in page.buttons] or ["- None found"])
    lines.append("")
    lines.append("## Affordances")
    lines.append("")
    lines.extend(
        [
            (
                f"- [{affordance.source}] {affordance.label} | {affordance.description} | "
                f"selector={affordance.selector} | confidence={affordance.confidence:.2f}"
            )
            for affordance in page.affordances
        ]
        or ["- None found"]
    )
    lines.append("")
    lines.append("## Overlay States")
    lines.append("")
    if page.overlay_states:
        for overlay in page.overlay_states:
            labels = ", ".join(overlay.new_affordance_labels) or "none"
            inputs = ", ".join(overlay.new_input_selectors) or "none"
            lines.append(
                f"- trigger={overlay.trigger_label} wait_ms={overlay.wait_ms} inputs={inputs} affordances={labels}"
            )
    else:
        lines.append("- None found")
    lines.append("")
    lines.append("## Forms")
    lines.append("")
    if page.forms:
        for form in page.forms:
            field_list = ", ".join(field.name or field.type for field in form.fields) or "none"
            lines.append(
                f"- action={form.action or 'n/a'} method={form.method or 'get'} fields={field_list}"
            )
    else:
        lines.append("- None found")

    return "\n".join(lines).strip() + "\n"


def slugify_page(page: PageDiscovery) -> str:
    base = page.title or page.url
    slug = "".join(char.lower() if char.isalnum() else "-" for char in base)
    return "-".join(bit for bit in slug.split("-") if bit)[:48] or "page"


def _navigation_paths(result: SiteDiscoveryResult) -> list[list[str]]:
    if not result.pages:
        return []

    home = result.pages[0]
    flows = [["Home", page.title] for page in result.pages[1:]]
    return flows or [["Home"]]


def _form_summary_lines(result: SiteDiscoveryResult) -> list[str]:
    lines: list[str] = []
    for page in result.pages:
        for form in page.forms:
            fields = ", ".join(field.name or field.type for field in form.fields[:8]) or "none"
            lines.append(
                f"- {page.title} ({page.url}) action={form.action or 'n/a'} method={form.method or 'get'} fields={fields}"
            )
    return lines


def _affordance_summary_lines(result: SiteDiscoveryResult) -> list[str]:
    lines: list[str] = []
    for page in result.pages:
        for affordance in page.affordances[:10]:
            lines.append(
                f"- {page.title} ({page.url}) [{affordance.source}] {affordance.label} "
                f"selector={affordance.selector} confidence={affordance.confidence:.2f} "
                f"description={affordance.description}"
            )
        for overlay in page.overlay_states:
            if not overlay.new_affordance_labels and not overlay.new_input_selectors:
                continue
            lines.append(
                f"- {page.title} overlay from {overlay.trigger_label} revealed "
                f"{', '.join(overlay.new_affordance_labels) or 'no named affordances'}"
            )
    return lines


def _frontmatter(data: dict) -> str:
    return "---\n" + "\n".join(_yaml_lines(data)) + "\n---\n"


def _yaml_lines(value, indent: int = 0) -> list[str]:
    prefix = "  " * indent
    if isinstance(value, dict):
        lines: list[str] = []
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                lines.append(f"{prefix}{key}:")
                lines.extend(_yaml_lines(item, indent + 1))
            else:
                lines.append(f"{prefix}{key}: {_yaml_scalar(item)}")
        return lines

    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, (dict, list)):
                lines.append(f"{prefix}-")
                lines.extend(_yaml_lines(item, indent + 1))
            else:
                lines.append(f"{prefix}- {_yaml_scalar(item)}")
        return lines

    return [f"{prefix}{_yaml_scalar(value)}"]


def _yaml_scalar(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))
