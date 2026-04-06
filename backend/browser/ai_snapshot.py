from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from backend.browser.affordance_extractor import ActiveOverlaySummary, AffordanceSummary


@dataclass(slots=True)
class SnapshotTarget:
    ref: int
    category: str
    kind: str
    label: str
    selector: str
    description: str
    role: str | None = None
    source: str | None = None
    confidence: float | None = None
    signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "category": self.category,
            "kind": self.kind,
            "label": self.label,
            "selector": self.selector,
            "description": self.description,
            "role": self.role,
            "source": self.source,
            "confidence": self.confidence,
            "signals": list(self.signals),
        }

    def prompt_line(self) -> str:
        parts = [f"{self.ref}:", self.kind]
        if self.role:
            lowered_role = self.role.lower()
            if lowered_role not in {"", self.kind.lower()}:
                parts.append(lowered_role)
        if self.label:
            parts.append(f'"{_truncate(self.label, 72)}"')

        hints: list[str] = []
        if self.category == "overlay":
            hints.append("overlay")
        if "search_keyword" in self.signals:
            hints.append("search")
        if self.kind == "result":
            hints.append("result")
        if hints:
            parts.append(f"[{','.join(hints)}]")
        return " ".join(part for part in parts if part).strip()


@dataclass(slots=True)
class PageSnapshot:
    url: str
    title: str
    targets: list[SnapshotTarget]
    viewport: dict[str, int] | None = None

    def lines(self) -> list[str]:
        return [target.prompt_line() for target in self.targets]

    def resolve(self, ref: int | str) -> SnapshotTarget | None:
        parsed_ref = _coerce_ref(ref)
        if parsed_ref is None:
            return None
        for target in self.targets:
            if target.ref == parsed_ref:
                return target
        return None

    def to_context(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "count": len(self.targets),
            "lines": self.lines(),
            "targets": [target.to_dict() for target in self.targets],
            "viewport": dict(self.viewport) if self.viewport is not None else None,
        }


class SnapshotRegistry:
    def __init__(self) -> None:
        self._ref_by_key: dict[str, int] = {}
        self._next_ref = 1

    def build(
        self,
        *,
        url: str,
        title: str,
        affordances: list[AffordanceSummary],
        active_overlays: list[ActiveOverlaySummary],
        viewport: dict[str, int] | None = None,
        limit: int = 12,
        overlay_limit: int = 4,
    ) -> PageSnapshot:
        scope = _page_scope(url)
        targets: list[SnapshotTarget] = []
        affordance_counts: dict[str, int] = {}
        overlay_counts: dict[str, int] = {}

        for affordance in affordances[: max(0, limit)]:
            signature = _affordance_signature(affordance)
            ordinal = affordance_counts.get(signature, 0) + 1
            affordance_counts[signature] = ordinal
            ref = self._ref_for_key(f"{scope}|candidate|{signature}|{ordinal}")
            targets.append(
                SnapshotTarget(
                    ref=ref,
                    category="candidate",
                    kind=affordance.type,
                    label=affordance.label,
                    selector=affordance.selector,
                    description=affordance.description,
                    role=affordance.role,
                    source=affordance.source,
                    confidence=round(affordance.confidence, 3),
                    signals=list(affordance.signals),
                )
            )

        for overlay in active_overlays[: max(0, overlay_limit)]:
            signature = _overlay_signature(overlay)
            ordinal = overlay_counts.get(signature, 0) + 1
            overlay_counts[signature] = ordinal
            ref = self._ref_for_key(f"{scope}|overlay|{signature}|{ordinal}")
            targets.append(
                SnapshotTarget(
                    ref=ref,
                    category="overlay",
                    kind="overlay",
                    label=overlay.label,
                    selector=overlay.selector,
                    description=f"Active {overlay.role} overlay.",
                    role=overlay.role,
                    source="overlay",
                )
            )

        targets.sort(key=lambda item: item.ref)
        return PageSnapshot(
            url=url,
            title=title,
            targets=targets,
            viewport=dict(viewport) if viewport is not None else None,
        )

    def _ref_for_key(self, key: str) -> int:
        existing = self._ref_by_key.get(key)
        if existing is not None:
            return existing
        ref = self._next_ref
        self._ref_by_key[key] = ref
        self._next_ref += 1
        return ref


def _page_scope(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or "/"
    return f"{parsed.netloc.lower()}|{path.rstrip('/') or '/'}"


def _affordance_signature(affordance: AffordanceSummary) -> str:
    return "|".join(
        [
            _normalize(affordance.type),
            _normalize(affordance.role),
            _normalize(affordance.label),
            _normalize(affordance.description),
            _normalize(affordance.trigger_label),
        ]
    )


def _overlay_signature(overlay: ActiveOverlaySummary) -> str:
    return "|".join(
        [
            _normalize(overlay.role),
            _normalize(overlay.label),
        ]
    )


def _normalize(value: str | None) -> str:
    return " ".join((value or "").split()).strip().lower()


def _truncate(value: str, limit: int) -> str:
    text = " ".join(value.split()).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _coerce_ref(value: int | str) -> int | None:
    if isinstance(value, int):
        return value if value > 0 else None
    candidate = str(value).strip()
    if candidate.isdigit():
        parsed = int(candidate)
        return parsed if parsed > 0 else None
    return None
