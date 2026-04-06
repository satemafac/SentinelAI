from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


AFFORDANCE_SCAN_SCRIPT = """
({ candidateLimit = 180 } = {}) => {
    const normalize = (value) => (value || "").replace(/\\s+/g, " ").trim();
    const cssEscape = (value) => {
        if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
            return CSS.escape(String(value));
        }
        return String(value).replace(/([ !"#$%&'()*+,./:;<=>?@[\\\\\\]^`{|}~])/g, "\\\\$1");
    };
    const attrEscape = (value) => String(value).replace(/\\\\/g, "\\\\\\\\").replace(/"/g, '\\"');
    const isVisible = (element) => {
        if (!element || !(element instanceof Element)) {
            return false;
        }

        const style = window.getComputedStyle(element);
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
            return false;
        }

        const rect = element.getBoundingClientRect();
        if (rect.width < 10 || rect.height < 10) {
            return false;
        }

        if (style.pointerEvents === "none" && !["input", "textarea", "select"].includes(element.tagName.toLowerCase())) {
            return false;
        }

        return true;
    };
    const hasIcon = (element) =>
        Boolean(
            element.querySelector("svg, img, [data-icon], [class*='icon' i], [class*='Icon']")
        );
    const anchorText = (element) => {
        const directLabel = element.closest("label");
        if (directLabel) {
            const text = normalize(directLabel.innerText);
            if (text) {
                return text;
            }
        }

        let current = element.parentElement;
        for (let depth = 0; current && depth < 4; depth += 1, current = current.parentElement) {
            const labelledBy = current.getAttribute("aria-label");
            if (labelledBy) {
                return normalize(labelledBy);
            }

            const heading = current.querySelector(":scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > label");
            if (heading) {
                const headingText = normalize(heading.innerText);
                if (headingText) {
                    return headingText;
                }
            }
        }

        return "";
    };
    const selectorFor = (element) => {
        if (!element || !(element instanceof Element)) {
            return "";
        }

        if (element.id) {
            return `#${cssEscape(element.id)}`;
        }

        const selectorAttrs = ["data-testid", "data-test", "data-qa", "name", "placeholder", "aria-label"];
        for (const attrName of selectorAttrs) {
            const attrValue = element.getAttribute(attrName);
            if (!attrValue) {
                continue;
            }

            const tag = element.tagName.toLowerCase();
            return `${tag}[${attrName}="${attrEscape(attrValue)}"]`;
        }

        const parts = [];
        let current = element;
        for (let depth = 0; current && current !== document.body && depth < 4; depth += 1, current = current.parentElement) {
            let part = current.tagName.toLowerCase();
            const stableClasses = Array.from(current.classList || [])
                .filter((value) => /^[a-zA-Z0-9_-]{1,32}$/.test(value))
                .slice(0, 2);
            if (stableClasses.length > 0) {
                part += `.${stableClasses.map((value) => cssEscape(value)).join(".")}`;
            }

            if (current.parentElement) {
                const siblings = Array.from(current.parentElement.children).filter(
                    (candidate) => candidate.tagName === current.tagName
                );
                if (siblings.length > 1) {
                    part += `:nth-of-type(${siblings.indexOf(current) + 1})`;
                }
            }

            parts.unshift(part);
            if (stableClasses.length > 0) {
                break;
            }
        }

        return parts.join(" > ");
    };
    const overlaySelector =
        "[role='dialog'], [role='listbox'], [role='menu'], [aria-modal='true'], [data-state='open'], [data-expanded='true']";
    const numericZIndex = (element) => {
        const parsed = Number.parseInt(window.getComputedStyle(element).zIndex || "", 10);
        return Number.isFinite(parsed) ? parsed : 0;
    };
    const overlayKeywords = (element) =>
        normalize(
            [
                element.getAttribute("aria-label"),
                element.id,
                element.className,
            ].join(" ")
        ).toLowerCase();
    const hasOverlayAncestor = (element) => {
        let current = element.parentElement;
        while (current && current !== document.body) {
            if (isOverlaySurface(current)) {
                return true;
            }
            current = current.parentElement;
        }
        return false;
    };
    const isOverlaySurface = (element) => {
        if (!element || !(element instanceof Element)) {
            return false;
        }
        if (!isVisible(element)) {
            return false;
        }
        if (element.matches("html, body")) {
            return false;
        }
        if (element.matches(overlaySelector)) {
            return true;
        }

        const style = window.getComputedStyle(element);
        if (style.position !== "fixed") {
            return false;
        }

        const rect = element.getBoundingClientRect();
        const viewportArea = Math.max(1, window.innerWidth * window.innerHeight);
        const area = rect.width * rect.height;
        if (rect.width < 220 || rect.height < 180 || area / viewportArea < 0.14) {
            return false;
        }

        const anchoredToEdge =
            rect.left <= 32 ||
            rect.right >= window.innerWidth - 32 ||
            rect.top <= 32 ||
            rect.bottom >= window.innerHeight - 32;
        if (!anchoredToEdge) {
            return false;
        }

        const hasKeyword = /(dialog|modal|drawer|sheet|popover|popup|message|messages|chat|notification|notifications|messenger|inbox)/.test(
            overlayKeywords(element)
        );
        const hasInteractiveDescendant = Boolean(
            element.querySelector(
                "button, input, textarea, select, [role='button'], [role='textbox'], [role='searchbox'], [role='listbox'], [role='menu']"
            )
        );
        const hasShadow = Boolean(style.boxShadow && style.boxShadow !== "none");
        return hasInteractiveDescendant && (hasKeyword || numericZIndex(element) >= 16 || hasShadow);
    };
    const overlayRootFor = (element) => {
        let current = element;
        while (current && current !== document.body) {
            if (isOverlaySurface(current)) {
                return current;
            }
            current = current.parentElement;
        }
        return null;
    };

    const nodes = Array.from(document.querySelectorAll("body *"));
    const candidates = [];
    const seen = new Set();

    for (const element of nodes) {
        if (candidates.length >= candidateLimit) {
            break;
        }

        if (!isVisible(element)) {
            continue;
        }

        const tag = element.tagName.toLowerCase();
        const role = normalize(element.getAttribute("role")).toLowerCase();
        const type = normalize(element.getAttribute("type")).toLowerCase();
        const text = normalize(element.innerText);
        const ariaLabel = normalize(element.getAttribute("aria-label"));
        const title = normalize(element.getAttribute("title"));
        const placeholder = normalize(element.getAttribute("placeholder"));
        const name = normalize(element.getAttribute("name"));
        const href = normalize(element.getAttribute("href"));
        const style = window.getComputedStyle(element);
        const cursorPointer = style.cursor === "pointer";
        const pointerEvents = normalize(style.pointerEvents);
        const tabIndex = element.tabIndex;
        const disabled = Boolean(element.disabled || element.getAttribute("aria-disabled") === "true");
        const readOnly = Boolean(element.readOnly || element.hasAttribute("readonly"));
        const onclick = typeof element.onclick === "function" || element.hasAttribute("onclick");
        const iconOnly = !text && !ariaLabel && !title && hasIcon(element);
        const semanticInput =
            ["input", "textarea", "select"].includes(tag) ||
            ["searchbox", "textbox", "combobox"].includes(role);
        const semanticTab = role === "tab";
        const semanticButton =
            tag === "button" ||
            (tag === "input" && ["button", "submit", "reset"].includes(type)) ||
            role === "button" ||
            semanticTab;
        const semanticLink = (tag === "a" && Boolean(href)) || role === "link";
        const resultLikeRole = ["option", "menuitem"].includes(role);
        const overlayRoot = overlayRootFor(element);
        const insideExpandedWidget = Boolean(
            element.closest("[aria-expanded='true'], [data-state='open'], [role='listbox'], [role='menu']")
        );
        const resultLike =
            resultLikeRole ||
            ((tag === "li" || tag === "div") &&
                insideExpandedWidget &&
                Boolean(text || ariaLabel || title));
        const pseudoClickable =
            !semanticInput &&
            !semanticButton &&
            !semanticLink &&
            (cursorPointer ||
                onclick ||
                tabIndex >= 0 ||
                Boolean(ariaLabel) ||
                Boolean(title) ||
                Boolean(element.getAttribute("data-testid")) ||
                Boolean(element.getAttribute("data-test")) ||
                Boolean(element.getAttribute("data-qa")));
        const label = text || ariaLabel || title || placeholder || name || href;
        if (!label && !iconOnly) {
            continue;
        }

        if (!semanticInput && !semanticButton && !semanticLink && !resultLike && !pseudoClickable) {
            continue;
        }

        const interactiveAncestor = element.closest(
            "button, a[href], input, textarea, select, [role='button'], [role='tab'], [role='link'], [role='searchbox'], [role='textbox'], [role='combobox'], [role='option']"
        );
        if (!semanticInput && interactiveAncestor && interactiveAncestor !== element) {
            continue;
        }

        let kind = "click";
        if (semanticInput) {
            kind = "input";
        } else if (resultLike) {
            kind = "result";
        }

        const selector = selectorFor(element);
        if (!selector) {
            continue;
        }

        const className = normalize(element.className);
        const keywordText = normalize(
            [
                ariaLabel,
                title,
                placeholder,
                name,
                className,
                role,
                text.length <= 120 ? text : "",
            ].join(" ")
        ).toLowerCase();
        const hasSearchCore = /(search|find|lookup|query)/.test(keywordText);
        const hasExplorerLookupCombo = /address/.test(keywordText) && /(object|txn|transaction)/.test(keywordText);
        const key = `${kind}|${selector}|${label}`;
        if (seen.has(key)) {
            continue;
        }

        seen.add(key);
        candidates.push({
            kind,
            tag,
            role,
            input_type: type,
            selector,
            label,
            text,
            aria_label: ariaLabel,
            title,
            placeholder,
            name,
            href,
            disabled,
            readonly: readOnly,
            cursor_pointer: cursorPointer,
            pointer_events: pointerEvents,
            onclick,
            tab_index: tabIndex,
            icon_only: iconOnly,
            in_overlay: Boolean(overlayRoot),
            overlay_role: overlayRoot
                ? normalize(overlayRoot.getAttribute("role")) || overlayRoot.tagName.toLowerCase()
                : null,
            overlay_label: overlayRoot
                ? normalize(overlayRoot.getAttribute("aria-label")) ||
                  normalize(overlayRoot.innerText).slice(0, 120)
                : null,
            anchor_text: anchorText(element),
            has_popup: Boolean(element.getAttribute("aria-haspopup")),
            expanded: element.getAttribute("aria-expanded") === "true",
            autocomplete: normalize(element.getAttribute("autocomplete")),
            search_like: hasSearchCore || hasExplorerLookupCombo,
            result_like: /(result|suggest|option|recent|history)/.test(keywordText) || resultLike,
            dataset_keys: Object.keys(element.dataset || {}),
            class_name: className,
        });
    }

    const overlays = nodes
        .filter((element) => isOverlaySurface(element) && !hasOverlayAncestor(element))
        .slice(0, 8)
        .map((element) => ({
            selector: selectorFor(element),
            role: normalize(element.getAttribute("role")) || element.tagName.toLowerCase(),
            label: normalize(element.getAttribute("aria-label")) || normalize(element.innerText).slice(0, 120),
        }));

    return { candidates, overlays };
}
"""

SEARCH_SIGNAL = "search_keyword"
RESULT_SIGNAL = "result_keyword"
SEMANTIC_INPUT_SIGNAL = "semantic_input"
SEMANTIC_BUTTON_SIGNAL = "semantic_button"
SEMANTIC_LINK_SIGNAL = "semantic_link"
POINTER_SIGNAL = "cursor_pointer"
CLICK_HANDLER_SIGNAL = "onclick"
KEYBOARD_SIGNAL = "keyboard_focusable"
OVERLAY_SIGNAL = "overlay_child"
POPUP_SIGNAL = "has_popup"
EXPANDED_SIGNAL = "expanded"
ICON_SIGNAL = "icon_only"
ANCHOR_SIGNAL = "anchor_text"
SELECTOR_SIGNAL = "strong_selector"
LINK_SIGNAL = "link_target"
DISABLED_SIGNAL = "disabled"
READ_ONLY_SIGNAL = "readonly"


@dataclass(slots=True)
class AffordanceSummary:
    type: str
    selector: str
    label: str
    description: str
    confidence: float
    source: str
    signals: list[str] = field(default_factory=list)
    role: str | None = None
    trigger_selector: str | None = None
    trigger_label: str | None = None


@dataclass(slots=True)
class OverlayStateSummary:
    trigger_selector: str
    trigger_label: str
    trigger_description: str
    wait_ms: int
    overlay_labels: list[str] = field(default_factory=list)
    new_input_selectors: list[str] = field(default_factory=list)
    new_affordance_labels: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ActiveOverlaySummary:
    selector: str
    role: str
    label: str


def summarize_active_overlays(raw_overlays: list[dict[str, Any]] | None) -> list[ActiveOverlaySummary]:
    overlays: list[ActiveOverlaySummary] = []
    seen: set[tuple[str, str, str]] = set()
    for item in raw_overlays or []:
        selector = _normalized_text(item.get("selector"))
        role = _normalized_text(item.get("role")) or "dialog"
        label = _normalized_text(item.get("label"))
        key = (selector, role.lower(), label.lower())
        if key in seen:
            continue
        seen.add(key)
        overlays.append(
            ActiveOverlaySummary(
                selector=selector,
                role=role,
                label=label,
            )
        )
    return overlays[:6]


def summarize_affordances(
    raw_candidates: list[dict[str, Any]] | None,
    *,
    limit: int = 12,
    source_override: str | None = None,
    trigger: AffordanceSummary | None = None,
) -> list[AffordanceSummary]:
    ranked: dict[tuple[str, str, str], AffordanceSummary] = {}
    for candidate in raw_candidates or []:
        affordance = _candidate_to_affordance(
            candidate,
            source_override=source_override,
            trigger=trigger,
        )
        if affordance is None:
            continue

        key = (affordance.type, affordance.selector, affordance.label.lower())
        existing = ranked.get(key)
        if existing is None or affordance.confidence > existing.confidence:
            ranked[key] = affordance

    ordered = sorted(
        ranked.values(),
        key=lambda item: (-item.confidence, item.label.lower(), item.selector),
    )
    return ordered[:limit]


def merge_affordances(
    primary: list[AffordanceSummary],
    secondary: list[AffordanceSummary],
    *,
    limit: int = 12,
) -> list[AffordanceSummary]:
    merged: dict[tuple[str, str, str], AffordanceSummary] = {}
    for affordance in [*primary, *secondary]:
        key = (affordance.type, affordance.selector, affordance.label.lower())
        existing = merged.get(key)
        if existing is None:
            merged[key] = affordance
            continue

        if affordance.confidence > existing.confidence:
            winner = affordance
            loser = existing
        else:
            winner = existing
            loser = affordance

        winner.signals = sorted({*winner.signals, *loser.signals})
        if winner.trigger_selector is None:
            winner.trigger_selector = loser.trigger_selector
        if winner.trigger_label is None:
            winner.trigger_label = loser.trigger_label
        merged[key] = winner

    return sorted(
        merged.values(),
        key=lambda item: (-item.confidence, item.label.lower(), item.selector),
    )[:limit]


def select_probe_candidates(
    affordances: list[AffordanceSummary],
    *,
    limit: int = 2,
) -> list[AffordanceSummary]:
    candidates: list[AffordanceSummary] = []
    for affordance in affordances:
        if affordance.type != "click":
            continue
        if affordance.confidence < 0.58:
            continue

        signal_set = set(affordance.signals)
        if LINK_SIGNAL in signal_set:
            continue
        if SEARCH_SIGNAL not in signal_set and POPUP_SIGNAL not in signal_set and ICON_SIGNAL not in signal_set:
            continue

        candidates.append(affordance)
        if len(candidates) >= limit:
            break

    return candidates


def summarize_overlay_state(
    *,
    trigger: AffordanceSummary,
    revealed_affordances: list[AffordanceSummary],
    raw_overlays: list[dict[str, Any]] | None,
    wait_ms: int,
) -> OverlayStateSummary | None:
    if not revealed_affordances and not raw_overlays:
        return None

    overlay_labels = [
        _normalized_text(item.get("label"))
        for item in raw_overlays or []
        if _normalized_text(item.get("label"))
    ]
    return OverlayStateSummary(
        trigger_selector=trigger.selector,
        trigger_label=trigger.label,
        trigger_description=trigger.description,
        wait_ms=wait_ms,
        overlay_labels=overlay_labels[:4],
        new_input_selectors=[
            affordance.selector for affordance in revealed_affordances if affordance.type == "input"
        ][:6],
        new_affordance_labels=[affordance.label for affordance in revealed_affordances][:6],
    )


def raw_candidate_identity(candidate: dict[str, Any]) -> tuple[str, str, str]:
    return (
        _normalized_text(candidate.get("kind")) or "click",
        _normalized_text(candidate.get("selector")),
        _normalized_text(candidate.get("label")).lower(),
    )


def raw_candidates_without_known(
    raw_candidates: list[dict[str, Any]] | None,
    known_candidates: set[tuple[str, str, str]],
) -> list[dict[str, Any]]:
    unseen: list[dict[str, Any]] = []
    for candidate in raw_candidates or []:
        if raw_candidate_identity(candidate) in known_candidates:
            continue
        unseen.append(candidate)
    return unseen


def _candidate_to_affordance(
    candidate: dict[str, Any],
    *,
    source_override: str | None,
    trigger: AffordanceSummary | None,
) -> AffordanceSummary | None:
    selector = _normalized_text(candidate.get("selector"))
    if not selector:
        return None

    label = _candidate_label(candidate)
    if not label:
        return None

    affordance_type = _normalized_text(candidate.get("kind")) or "click"
    if affordance_type == "click" and len(label) > 180:
        return None

    confidence = _score_candidate(candidate)
    if confidence < 0.35:
        return None

    source = source_override or _detect_source(candidate)
    signals = _candidate_signals(candidate)
    description = _candidate_description(
        candidate,
        affordance_type=affordance_type,
        source=source,
        trigger=trigger,
    )
    return AffordanceSummary(
        type=affordance_type,
        selector=selector,
        label=label,
        description=description,
        confidence=round(confidence, 2),
        source=source,
        signals=signals,
        role=_normalized_text(candidate.get("role")) or None,
        trigger_selector=trigger.selector if trigger is not None else None,
        trigger_label=trigger.label if trigger is not None else None,
    )


def _score_candidate(candidate: dict[str, Any]) -> float:
    kind = (_normalized_text(candidate.get("kind")) or "click").lower()
    tag = (_normalized_text(candidate.get("tag")) or "").lower()
    role = (_normalized_text(candidate.get("role")) or "").lower()
    label = _candidate_label(candidate)
    score = 0.0

    if kind == "input":
        score += 0.55
    elif kind == "result":
        score += 0.48
    elif tag == "button" or role in {"button", "tab"}:
        score += 0.5
    elif candidate.get("href") or role == "link":
        score += 0.44
    else:
        score += 0.32

    if candidate.get("search_like"):
        score += 0.18
    if candidate.get("result_like"):
        score += 0.12
    if candidate.get("aria_label") or candidate.get("title") or candidate.get("placeholder"):
        score += 0.12
    if label and 2 <= len(label) <= 80:
        score += 0.1
    if candidate.get("cursor_pointer"):
        score += 0.08
    if candidate.get("onclick"):
        score += 0.08
    if int(candidate.get("tab_index") or -1) >= 0:
        score += 0.05
    if candidate.get("has_popup"):
        score += 0.08
    if candidate.get("expanded"):
        score += 0.07
    if candidate.get("in_overlay"):
        score += 0.06
    if candidate.get("icon_only"):
        score += 0.04
    if _normalized_text(candidate.get("anchor_text")):
        score += 0.04
    if _has_strong_selector(_normalized_text(candidate.get("selector"))):
        score += 0.05

    if not label:
        score -= 0.25
    if candidate.get("disabled"):
        score -= 0.25
    if candidate.get("readonly"):
        score -= 0.18
    if tag in {"div", "span"} and not (
        candidate.get("cursor_pointer")
        or candidate.get("onclick")
        or int(candidate.get("tab_index") or -1) >= 0
        or candidate.get("aria_label")
        or candidate.get("search_like")
    ):
        score -= 0.12

    return max(0.0, min(score, 0.99))


def _candidate_signals(candidate: dict[str, Any]) -> list[str]:
    signals: list[str] = []
    kind = (_normalized_text(candidate.get("kind")) or "click").lower()
    tag = (_normalized_text(candidate.get("tag")) or "").lower()
    role = (_normalized_text(candidate.get("role")) or "").lower()

    if kind == "input":
        signals.append(SEMANTIC_INPUT_SIGNAL)
    if tag == "button" or role in {"button", "tab"}:
        signals.append(SEMANTIC_BUTTON_SIGNAL)
    if candidate.get("href") or role == "link":
        signals.append(LINK_SIGNAL)
        signals.append(SEMANTIC_LINK_SIGNAL)
    if candidate.get("cursor_pointer"):
        signals.append(POINTER_SIGNAL)
    if candidate.get("onclick"):
        signals.append(CLICK_HANDLER_SIGNAL)
    if int(candidate.get("tab_index") or -1) >= 0:
        signals.append(KEYBOARD_SIGNAL)
    if candidate.get("in_overlay"):
        signals.append(OVERLAY_SIGNAL)
    if candidate.get("has_popup"):
        signals.append(POPUP_SIGNAL)
    if candidate.get("expanded"):
        signals.append(EXPANDED_SIGNAL)
    if candidate.get("icon_only"):
        signals.append(ICON_SIGNAL)
    if candidate.get("search_like"):
        signals.append(SEARCH_SIGNAL)
    if candidate.get("result_like"):
        signals.append(RESULT_SIGNAL)
    if _normalized_text(candidate.get("anchor_text")):
        signals.append(ANCHOR_SIGNAL)
    if _has_strong_selector(_normalized_text(candidate.get("selector"))):
        signals.append(SELECTOR_SIGNAL)
    if candidate.get("disabled"):
        signals.append(DISABLED_SIGNAL)
    if candidate.get("readonly"):
        signals.append(READ_ONLY_SIGNAL)

    return sorted(set(signals))


def _candidate_description(
    candidate: dict[str, Any],
    *,
    affordance_type: str,
    source: str,
    trigger: AffordanceSummary | None,
) -> str:
    anchor = _normalized_text(candidate.get("anchor_text"))
    if affordance_type == "input":
        if source == "dynamic" and trigger is not None:
            base = f"Revealed input after clicking {trigger.label}"
        elif candidate.get("search_like"):
            base = "Search input surface"
        else:
            base = "Input surface"
    elif _normalized_text(candidate.get("role")).lower() == "tab":
        base = "Tab control"
    elif affordance_type == "result":
        base = "Autocomplete or result row"
    elif candidate.get("search_like"):
        base = "Search launcher or trigger"
    elif candidate.get("icon_only"):
        base = "Icon-only control"
    else:
        base = "Clickable control"

    if anchor:
        return f"{base} in {anchor}"
    return base


def _detect_source(candidate: dict[str, Any]) -> str:
    kind = (_normalized_text(candidate.get("kind")) or "click").lower()
    tag = (_normalized_text(candidate.get("tag")) or "").lower()
    role = (_normalized_text(candidate.get("role")) or "").lower()
    if kind == "input" or tag in {"button", "input", "textarea", "select"} or role in {
        "button",
        "tab",
        "link",
        "searchbox",
        "textbox",
        "combobox",
        "option",
    }:
        return "semantic"
    return "pseudo"


def _candidate_label(candidate: dict[str, Any]) -> str:
    for key in ("label", "text", "aria_label", "title", "placeholder", "name", "href"):
        value = _normalized_text(candidate.get(key))
        if value:
            return value
    return ""


def _has_strong_selector(selector: str) -> bool:
    return bool(
        selector.startswith("#")
        or "[data-testid=" in selector
        or "[data-test=" in selector
        or "[data-qa=" in selector
        or "[name=" in selector
        or "[placeholder=" in selector
    )


def _normalized_text(value: Any) -> str:
    return " ".join(str(value or "").split())
