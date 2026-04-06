from __future__ import annotations

import re
from typing import Any


OVERLAY_OBSTRUCTION_TOKENS = (
    "not visible",
    "hidden",
    "disabled",
    "covered",
    "obscured",
    "intercepts pointer events",
    "receives pointer events",
    "another element",
    "would receive the click",
)

_OVERLAY_DISMISS_EXACT_LABELS = {
    "close",
    "dismiss",
    "hide",
    "collapse",
    "minimize",
}
_OVERLAY_DISMISS_VERBS = {"close", "dismiss", "hide", "collapse", "minimize"}
_OVERLAY_DISMISS_PRIORITY_NOUNS = {
    "dialog",
    "modal",
    "overlay",
    "popup",
    "drawer",
    "sheet",
    "panel",
    "sidebar",
}
_OVERLAY_NOUNS = {
    "dialog",
    "modal",
    "overlay",
    "popup",
    "drawer",
    "sheet",
    "panel",
    "sidebar",
    "message",
    "messages",
    "chat",
    "notification",
    "notifications",
    "inbox",
    "messenger",
}


def has_visible_overlay(page_context: dict[str, Any]) -> bool:
    if page_context.get("overlay_states"):
        return True
    if page_context.get("active_overlays"):
        return True
    return any(
        "overlay_child" in {str(signal) for signal in item.get("signals", []) or []}
        for item in page_context.get("affordances", []) or []
    )


def overlay_dismiss_target(page_context: dict[str, Any]) -> str | None:
    candidates: list[tuple[float, str]] = []

    for item in _overlay_dismiss_candidates(page_context):
        label = _normalized_text(item.get("label"))
        selector = _normalized_text(item.get("selector"))
        score = _overlay_dismiss_score(
            label=label,
            selector=selector,
            signals={str(signal) for signal in item.get("signals", []) or []},
            confidence=float(item.get("confidence") or 0.0),
        )
        if score <= 0:
            continue

        target = selector or label
        if target:
            candidates.append((score, target))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def overlay_obstruction_present(page_context: dict[str, Any]) -> bool:
    return has_visible_overlay(page_context) or overlay_dismiss_target(page_context) is not None


def overlay_obstruction_reduced(
    before_context: dict[str, Any],
    after_context: dict[str, Any],
) -> bool:
    before_keys = _overlay_keys(before_context)
    after_keys = _overlay_keys(after_context)

    if before_keys and not after_keys:
        return True
    if before_keys and len(after_keys) < len(before_keys):
        return True
    if before_keys and before_keys != after_keys and not overlay_obstruction_present(after_context):
        return True

    before_present = overlay_obstruction_present(before_context)
    after_present = overlay_obstruction_present(after_context)
    return before_present and not after_present


def _overlay_keys(page_context: dict[str, Any]) -> set[tuple[str, str, str]]:
    keys: set[tuple[str, str, str]] = set()
    for item in page_context.get("active_overlays", []) or []:
        selector = _normalized_text(item.get("selector"))
        role = _normalized_text(item.get("role"))
        label = _normalized_text(item.get("label"))
        keys.add((selector, role.lower(), label.lower()))
    return keys


def _normalized_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _overlay_dismiss_candidates(page_context: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = [
        item
        for item in page_context.get("affordances", []) or []
        if _normalized_text(item.get("type")) in {"click", "result"}
    ]

    snapshot = page_context.get("snapshot")
    if not isinstance(snapshot, dict):
        return candidates

    for item in snapshot.get("targets", []) or []:
        if not isinstance(item, dict):
            continue
        kind = _normalized_text(item.get("kind"))
        category = _normalized_text(item.get("category"))
        if kind not in {"click", "result"} and category != "overlay":
            continue
        candidates.append(
            {
                "label": item.get("label"),
                "selector": item.get("selector"),
                "signals": item.get("signals", []),
                "confidence": item.get("confidence"),
            }
        )
    return candidates


def _overlay_dismiss_score(
    *,
    label: str,
    selector: str,
    signals: set[str],
    confidence: float,
) -> float:
    if not label and not selector:
        return 0.0

    lowered_label = label.lower()
    lowered_selector = selector.lower()
    label_tokens = set(re.findall(r"[a-z0-9]+", lowered_label))
    selector_tokens = set(re.findall(r"[a-z0-9]+", lowered_selector))
    combined_tokens = label_tokens | selector_tokens
    has_overlay_signal = "overlay_child" in signals
    has_dismiss_verb = bool(combined_tokens & _OVERLAY_DISMISS_VERBS)
    has_overlay_noun = bool(combined_tokens & _OVERLAY_NOUNS)
    has_priority_noun = bool(combined_tokens & _OVERLAY_DISMISS_PRIORITY_NOUNS)

    if lowered_label not in _OVERLAY_DISMISS_EXACT_LABELS and not has_dismiss_verb:
        return 0.0

    score = 0.0
    if lowered_label in _OVERLAY_DISMISS_EXACT_LABELS:
        score += 4.0
    if has_dismiss_verb and (has_overlay_signal or has_overlay_noun):
        score += 3.0
    elif has_dismiss_verb:
        score += 1.2
    if has_overlay_signal:
        score += 1.6
    if has_overlay_noun:
        score += 0.8
    if has_priority_noun:
        score += 1.8
    score += confidence
    return score
