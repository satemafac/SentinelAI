from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from typing import Any

import httpx

from backend.config import Settings, get_settings


_AGENT_SYSTEM_PROMPT = (
    "You are a browser QA agent. Return exactly one browser CLI command and nothing else. "
    "Allowed commands: navigate <url-or-path>, click_ref <ref>, type_ref <ref> \"<text>\", "
    "wait_for load <domcontentloaded|load|networkidle>, wait_for url \"<pattern>\", "
    "wait_for visible <ref>, wait_for interactive <ref>, wait_for js \"<predicate>\", "
    "wait_for timeout <milliseconds>, scroll <pixels>, finish, fail \"<reason>\". "
    "When credentials are provided, use them exactly, match them to the correct field, "
    "and never invent placeholder or demo credentials."
)


@dataclass(slots=True)
class BrowserAgentConfig:
    provider: str
    model: str
    api_key: str
    max_steps: int = 8


@dataclass(slots=True)
class AgentDecision:
    action: str
    target: str = ""
    text: str = ""
    reason: str = ""
    command: str = ""
    ref: str = ""
    wait_kind: str = ""
    timeout_ms: int | None = None


class BrowserAgent:
    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._http_client = httpx.Client(
            http2=_http2_available(),
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
            timeout=self._settings.browser_agent_decision_timeout_seconds,
        )

    def decide_next_action(
        self,
        *,
        goal: str,
        stop_condition: str,
        credentials_hint: str | None,
        page_context: dict[str, Any],
        history: list[str],
        config: BrowserAgentConfig,
    ) -> AgentDecision:
        provider = config.provider.lower()
        prompt = _browser_agent_prompt(
            goal=goal,
            stop_condition=stop_condition,
            credentials_hint=credentials_hint,
            page_context=page_context,
            history=history,
            history_limit=self._settings.browser_agent_history_limit,
            body_preview_chars=self._settings.browser_agent_prompt_body_preview_chars,
        )

        if provider == "openai":
            content = self._ask_openai(prompt=prompt, config=config)
        elif provider == "anthropic":
            content = self._ask_anthropic(prompt=prompt, config=config)
        else:
            raise ValueError("Browser-agent mode requires a model-backed provider.")

        return _extract_decision(content)

    def _ask_openai(self, *, prompt: str, config: BrowserAgentConfig) -> str:
        payload = {
            "model": config.model,
            "messages": [
                {"role": "system", "content": _AGENT_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        response = self._http_client.post(
            f"{self._settings.planner_openai_base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {config.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        _ensure_provider_success("OpenAI", response)
        payload = response.json()
        return _openai_message_text(payload["choices"][0]["message"])

    def _ask_anthropic(self, *, prompt: str, config: BrowserAgentConfig) -> str:
        response = self._http_client.post(
            f"{self._settings.planner_anthropic_base_url.rstrip('/')}/messages",
            headers={
                "x-api-key": config.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": config.model,
                "max_tokens": self._settings.browser_agent_response_max_tokens,
                "messages": [{"role": "user", "content": prompt}],
                "system": _AGENT_SYSTEM_PROMPT,
            },
        )
        _ensure_provider_success("Anthropic", response)
        payload = response.json()
        blocks = payload.get("content", [])
        return "".join(block.get("text", "") for block in blocks if block.get("type") == "text")


def _browser_agent_prompt(
    *,
    goal: str,
    stop_condition: str,
    credentials_hint: str | None,
    page_context: dict[str, Any],
    history: list[str],
    history_limit: int,
    body_preview_chars: int,
) -> str:
    history_text = history[-max(1, history_limit) :] if history else ["No prior browser actions yet."]
    compact_context = _compact_page_context(page_context, body_preview_chars=body_preview_chars)
    snapshot_lines = compact_context.get("snapshot_lines") or []
    active_overlays = compact_context.get("active_overlays") or []
    visible_inputs = _prompt_visible_inputs(page_context)
    credential_lines = _prompt_credentials_lines(credentials_hint)
    overlay_labels = [
        str(item.get("label") or item.get("role") or "").strip()
        for item in active_overlays
        if isinstance(item, dict)
    ]
    body_preview = str(compact_context.get("body_preview") or "").strip()

    return (
        "Choose exactly one next browser CLI command for the mission.\n\n"
        f"Goal:\n{goal}\n\n"
        f"Stop condition:\n{stop_condition or 'None provided'}\n\n"
        f"Credentials hint:\n{credentials_hint or 'None provided'}\n\n"
        "Credential mapping:\n"
        f"{chr(10).join(credential_lines) if credential_lines else 'No structured credentials parsed.'}\n\n"
        f"Recent history:\n{_compact_json(history_text)}\n\n"
        f"Page URL: {compact_context.get('url') or ''}\n"
        f"Page title: {compact_context.get('title') or ''}\n"
        f"Active overlays: {', '.join(label for label in overlay_labels if label) or 'none'}\n\n"
        "Visible inputs:\n"
        f"{chr(10).join(visible_inputs) if visible_inputs else 'No visible inputs recorded.'}\n\n"
        "Snapshot refs:\n"
        f"{chr(10).join(snapshot_lines) if snapshot_lines else 'No snapshot refs available.'}\n\n"
        f"Body preview:\n{body_preview or 'No body preview available.'}\n\n"
        "Command rules:\n"
        "- Prefer click_ref and type_ref when a relevant snapshot ref exists.\n"
        "- When credentials are provided and login fields are visible, use type_ref on the matching email/username and password refs before clicking submit.\n"
        "- Match email or username values only to email or username fields, and passwords only to password fields.\n"
        "- Never invent demo, placeholder, or guessed credentials when a credentials hint is provided.\n"
        "- Do not repeat the same failed type_ref on the same ref with the same text.\n"
        "- Use wait_for timeout only when there is no better wait predicate.\n"
        "- If a dialog or overlay is active, operate on visible overlay refs instead of guessing background actions.\n"
        "- Treat failed actions in Recent history as feedback and choose a different move instead of repeating the same action.\n"
        "- If the mission appears complete, return finish.\n"
        '- If the page is blocked and no safe next move is visible, return fail "reason".\n\n'
        "Examples:\n"
        'click_ref 3\n'
        'type_ref 5 "user@example.com"\n'
        'type_ref 6 "Password123!"\n'
        'type_ref 7 "hello world"\n'
        'wait_for visible 7\n'
        'wait_for url "**/dashboard"\n'
        'navigate "/pricing"\n'
        "finish"
    )


def _compact_page_context(page_context: dict[str, Any], *, body_preview_chars: int) -> dict[str, Any]:
    compact_context = dict(page_context)
    for key, limit in {
        "headings": 4,
        "buttons": 12,
        "tabs": 10,
        "links": 8,
        "inputs": 8,
        "affordances": 10,
        "overlay_states": 4,
        "active_overlays": 4,
        "snapshot_lines": 18,
    }.items():
        value = compact_context.get(key)
        if isinstance(value, list):
            compact_context[key] = value[:limit]

    snapshot = compact_context.get("snapshot")
    if isinstance(snapshot, dict):
        snapshot = dict(snapshot)
        lines = snapshot.get("lines")
        if isinstance(lines, list):
            snapshot["lines"] = lines[:18]
        targets = snapshot.get("targets")
        if isinstance(targets, list):
            compact_targets: list[dict[str, Any]] = []
            for item in targets[:18]:
                if not isinstance(item, dict):
                    continue
                compact_targets.append(
                    {
                        "ref": item.get("ref"),
                        "kind": item.get("kind"),
                        "label": item.get("label"),
                        "role": item.get("role"),
                    }
                )
            snapshot["targets"] = compact_targets
        compact_context["snapshot"] = snapshot

    body_preview = compact_context.get("body_preview")
    if isinstance(body_preview, str):
        compact_context["body_preview"] = body_preview[: max(120, body_preview_chars)].strip()
    return compact_context


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _prompt_visible_inputs(page_context: dict[str, Any], *, limit: int = 6) -> list[str]:
    lines: list[str] = []
    for item in page_context.get("inputs", []) or []:
        if not isinstance(item, dict):
            continue
        label = _truncate_prompt(str(item.get("label") or item.get("type") or "input").strip(), 48)
        input_type = str(item.get("type") or "").strip()
        selector = _truncate_prompt(str(item.get("selector") or "").strip(), 64)
        parts = [label]
        if input_type and input_type.lower() not in {"", label.lower()}:
            parts.append(f"type={input_type}")
        if selector:
            parts.append(f"selector={selector}")
        lines.append(f"- {' | '.join(part for part in parts if part)}")
        if len(lines) >= limit:
            break
    return lines


def _prompt_credentials_lines(credentials_hint: str | None) -> list[str]:
    text = (credentials_hint or "").strip()
    if not text:
        return []

    lines: list[str] = []
    email_match = re.search(r"([A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,})", text, flags=re.IGNORECASE)
    if email_match is not None:
        lines.append(f"- email: {email_match.group(1)}")

    username_match = re.search(
        r"(?:username|user|login)(?:\s*(?:is|=|:))?\s*([^\s,;]+)",
        text,
        flags=re.IGNORECASE,
    )
    if username_match is not None and not any(line.startswith("- username:") for line in lines):
        candidate = username_match.group(1).strip().strip("\"'")
        if candidate and "@" not in candidate:
            lines.append(f"- username: {candidate}")

    slash_match = re.search(
        r"([A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,})\s*/\s*([^\s,;]+)",
        text,
        flags=re.IGNORECASE,
    )
    password_match = re.search(
        r"\bpassword\b(?:\s*(?:is|=|:))?\s*([^\s,;]+)",
        text,
        flags=re.IGNORECASE,
    )
    password_value = ""
    if slash_match is not None:
        password_value = slash_match.group(2).strip().strip("\"'")
    elif password_match is not None:
        password_value = password_match.group(1).strip().strip("\"'")
    if password_value:
        lines.append(f"- password: {password_value}")

    raw_hint = _truncate_prompt(text, 180)
    if not lines:
        lines.append(f"- raw hint: {raw_hint}")
    elif raw_hint not in {line.removeprefix('- raw hint: ') for line in lines}:
        lines.append(f"- raw hint: {raw_hint}")
    return lines


def _truncate_prompt(value: str, limit: int) -> str:
    text = " ".join(value.split()).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _http2_available() -> bool:
    try:
        import h2  # noqa: F401
    except ImportError:
        return False
    return True


def _extract_decision(content: str | dict[str, Any] | list[Any]) -> AgentDecision:
    try:
        payload = _extract_json_payload(content)
    except ValueError as exc:
        cli_decision = _extract_cli_decision(content)
        if cli_decision is not None:
            return cli_decision
        fallback = _extract_decision_from_text(content)
        if fallback is not None:
            return fallback
        preview = _response_preview(content)
        raise ValueError(f"{exc} Raw response preview: {preview}") from exc
    return _decision_from_payload(payload)


def _decision_from_payload(payload: dict[str, Any]) -> AgentDecision:
    command = str(payload.get("command", "")).strip()
    if command:
        return _parse_cli_command(command)

    action = str(payload.get("action", "")).strip().lower()
    if action not in {
        "open",
        "click",
        "type",
        "scroll",
        "wait",
        "finish",
        "fail",
        "navigate",
        "click_ref",
        "type_ref",
        "wait_for",
    }:
        raise ValueError(f"Unsupported agent action: {action or 'empty'}.")
    return AgentDecision(
        action=action,
        target=str(payload.get("target", "")).strip(),
        text=str(payload.get("text", "")).strip(),
        reason=str(payload.get("reason", "")).strip(),
        command=command,
        ref=str(payload.get("ref", payload.get("target", ""))).strip(),
        wait_kind=str(payload.get("wait_kind", payload.get("predicate", ""))).strip().lower(),
        timeout_ms=_parse_timeout_ms(payload.get("timeout_ms")),
    )


def _extract_json_payload(content: str | dict[str, Any] | list[Any]) -> dict[str, Any]:
    if isinstance(content, dict):
        return content

    if isinstance(content, list):
        content = _stringify_content_blocks(content)

    candidate = content.strip()
    if not candidate:
        raise ValueError("Agent response did not contain JSON.")

    for raw_candidate in (
        candidate,
        _strip_code_fence(candidate),
    ):
        if not raw_candidate:
            continue
        try:
            parsed = json.loads(raw_candidate)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(parsed, dict):
                return parsed

    match = re.search(r"\{.*\}", candidate, flags=re.DOTALL)
    if match is None:
        preview = candidate[:180]
        raise ValueError(f"Agent response did not contain JSON. Preview: {preview}")

    payload = json.loads(match.group(0))
    if not isinstance(payload, dict):
        raise ValueError("Agent response JSON was not an object.")
    return payload


def _extract_cli_decision(content: str | dict[str, Any] | list[Any]) -> AgentDecision | None:
    if isinstance(content, dict):
        text = json.dumps(content, ensure_ascii=True)
    elif isinstance(content, list):
        text = _stringify_content_blocks(content)
    else:
        text = content

    candidate = _strip_code_fence(text).strip()
    if not candidate:
        return None

    for line in candidate.splitlines():
        trimmed = line.strip().strip("`")
        if not trimmed:
            continue
        try:
            return _parse_cli_command(trimmed)
        except ValueError:
            continue
    return None


def _parse_cli_command(command: str) -> AgentDecision:
    raw_command = " ".join(command.split()).strip()
    if not raw_command:
        raise ValueError("Agent command was empty.")

    command_body, _, reason_comment = raw_command.partition("#")
    tokens = shlex.split(command_body.strip())
    if not tokens:
        raise ValueError("Agent command was empty.")

    verb = tokens[0].lower()
    reason = reason_comment.strip()
    if verb in {"navigate", "goto", "open"}:
        if len(tokens) < 2:
            raise ValueError("Navigate commands require a URL or path.")
        target = " ".join(tokens[1:]).strip()
        return AgentDecision(
            action="navigate" if verb != "open" else "open",
            target=target,
            reason=reason,
            command=raw_command,
        )

    if verb in {"click_ref", "click"}:
        if len(tokens) < 2:
            raise ValueError("Click commands require a target.")
        target = tokens[1].strip()
        if target.isdigit():
            return AgentDecision(
                action="click_ref",
                target=target,
                ref=target,
                reason=reason,
                command=raw_command,
            )
        return AgentDecision(
            action="click",
            target=" ".join(tokens[1:]).strip(),
            reason=reason,
            command=raw_command,
        )

    if verb in {"type_ref", "type"}:
        if len(tokens) < 3:
            raise ValueError("Type commands require a target and text.")
        target = tokens[1].strip()
        text_value = " ".join(tokens[2:]).strip()
        if target.isdigit():
            return AgentDecision(
                action="type_ref",
                target=target,
                ref=target,
                text=text_value,
                reason=reason,
                command=raw_command,
            )
        return AgentDecision(
            action="type",
            target=target,
            text=text_value,
            reason=reason,
            command=raw_command,
        )

    if verb in {"wait_for", "wait"}:
        if len(tokens) == 2 and tokens[1].isdigit():
            return AgentDecision(
                action="wait",
                target=tokens[1],
                reason=reason,
                command=raw_command,
            )
        wait_kind, target, timeout_ms = _parse_wait_tokens(tokens[1:])
        decision = AgentDecision(
            action="wait_for",
            target=target,
            reason=reason,
            command=raw_command,
            wait_kind=wait_kind,
            timeout_ms=timeout_ms,
        )
        if wait_kind in {"visible", "interactive", "enabled"} and target.isdigit():
            decision.ref = target
        return decision

    if verb == "scroll":
        if len(tokens) == 1:
            amount = "900"
        elif len(tokens) == 2 and re.fullmatch(r"-?\d+", tokens[1]):
            amount = tokens[1]
        elif len(tokens) == 3 and tokens[1].lower() in {"up", "down"} and re.fullmatch(r"\d+", tokens[2]):
            magnitude = int(tokens[2])
            amount = str(-magnitude if tokens[1].lower() == "up" else magnitude)
        else:
            raise ValueError("Scroll commands must be 'scroll <pixels>' or 'scroll up|down <pixels>'.")
        return AgentDecision(
            action="scroll",
            target=amount,
            reason=reason,
            command=raw_command,
        )

    if verb == "finish":
        return AgentDecision(action="finish", reason=reason, command=raw_command)

    if verb == "fail":
        message = " ".join(tokens[1:]).strip()
        return AgentDecision(
            action="fail",
            target=message,
            reason=message or reason,
            command=raw_command,
        )

    raise ValueError(f"Unsupported agent command: {verb}")


def _parse_wait_tokens(tokens: list[str]) -> tuple[str, str, int | None]:
    if not tokens:
        raise ValueError("Wait commands require a predicate.")

    timeout_ms: int | None = None
    work_tokens = list(tokens)
    if len(work_tokens) >= 2:
        parsed_timeout = _parse_timeout_ms(work_tokens[-1])
        if parsed_timeout is not None:
            timeout_ms = parsed_timeout
            work_tokens = work_tokens[:-1]

    if not work_tokens:
        raise ValueError("Wait commands require a predicate.")

    head = work_tokens[0].lower()
    if ":" in head:
        wait_kind, target = head.split(":", 1)
        return _normalize_wait_kind(wait_kind), target.strip(), timeout_ms

    if head == "timeout":
        if len(work_tokens) < 2:
            raise ValueError("wait_for timeout requires milliseconds.")
        parsed = _parse_timeout_ms(work_tokens[1])
        if parsed is None:
            raise ValueError("wait_for timeout requires milliseconds.")
        return "timeout", str(parsed), timeout_ms

    if head == "load":
        if len(work_tokens) < 2:
            raise ValueError("wait_for load requires a load state.")
        return "load", work_tokens[1].strip().lower(), timeout_ms

    if len(work_tokens) < 2:
        raise ValueError("wait_for requires a predicate and target.")

    return _normalize_wait_kind(head), " ".join(work_tokens[1:]).strip(), timeout_ms


def _normalize_wait_kind(value: str) -> str:
    lowered = value.strip().lower()
    aliases = {
        "visible": "visible",
        "interactive": "interactive",
        "enabled": "enabled",
        "url": "url",
        "js": "js",
        "javascript": "js",
        "load": "load",
        "timeout": "timeout",
        "networkidle": "load",
    }
    normalized = aliases.get(lowered)
    if normalized is None:
        raise ValueError(f"Unsupported wait predicate: {value}")
    return normalized


def _parse_timeout_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 else None
    if value is None:
        return None
    candidate = str(value).strip().lower()
    if not candidate:
        return None
    match = re.fullmatch(r"(\d+)(ms|s)?", candidate)
    if match is None:
        return None
    amount = int(match.group(1))
    unit = match.group(2) or "ms"
    return amount * 1000 if unit == "s" else amount


def _extract_decision_from_text(content: str | dict[str, Any] | list[Any]) -> AgentDecision | None:
    if isinstance(content, dict):
        text = json.dumps(content, ensure_ascii=True)
    elif isinstance(content, list):
        text = _stringify_content_blocks(content)
    else:
        text = content

    candidate = text.strip()
    if not candidate:
        return None

    action = _extract_field_value(candidate, "action")
    if action is None:
        action_match = re.search(
            r"\b(open|click|type|scroll|wait|finish|fail|navigate|click_ref|type_ref|wait_for)\b",
            candidate,
            flags=re.IGNORECASE,
        )
        if action_match is not None:
            action = action_match.group(1).lower()

    if action is None:
        return None
    action = action.strip().lower()
    if action not in {
        "open",
        "click",
        "type",
        "scroll",
        "wait",
        "finish",
        "fail",
        "navigate",
        "click_ref",
        "type_ref",
        "wait_for",
    }:
        return None

    target = _extract_field_value(candidate, "target") or ""
    typed_text = _extract_field_value(candidate, "text")
    if typed_text is None:
        typed_text = _extract_field_value(candidate, "input") or ""
    reason = _extract_field_value(candidate, "reason")
    if reason is None:
        reason = _extract_field_value(candidate, "because") or ""

    return AgentDecision(
        action=action,
        target=target.strip(),
        text=typed_text.strip(),
        reason=reason.strip(),
        command="",
        ref=target.strip() if action in {"click_ref", "type_ref"} else "",
        wait_kind=_extract_field_value(candidate, "wait_kind") or _extract_field_value(candidate, "predicate") or "",
        timeout_ms=_parse_timeout_ms(_extract_field_value(candidate, "timeout_ms")),
    )


def _extract_field_value(content: str, field_name: str) -> str | None:
    quoted = re.search(
        rf'"{re.escape(field_name)}"\s*:\s*"([^"]*)"',
        content,
        flags=re.IGNORECASE,
    )
    if quoted is not None:
        value = quoted.group(1).strip()
        return value or None

    line_match = re.search(
        rf"(?m)^\s*{re.escape(field_name)}\s*[:=-]\s*(.+?)\s*$",
        content,
        flags=re.IGNORECASE,
    )
    if line_match is not None:
        value = line_match.group(1).strip().strip("`\"'")
        return value or None

    inline_match = re.search(
        rf"\b{re.escape(field_name)}\s*[:=-]\s*([^,\n]+)",
        content,
        flags=re.IGNORECASE,
    )
    if inline_match is not None:
        value = inline_match.group(1).strip().strip("`\"'")
        return value or None

    return None


def _response_preview(content: str | dict[str, Any] | list[Any], *, max_chars: int = 320) -> str:
    if isinstance(content, dict):
        text = json.dumps(content, ensure_ascii=True)
    elif isinstance(content, list):
        text = _stringify_content_blocks(content)
    else:
        text = str(content)

    normalized = " ".join(text.split())
    if not normalized:
        return "<empty>"
    if len(normalized) <= max_chars:
        return normalized
    return normalized[:max_chars] + "..."


def _strip_code_fence(content: str) -> str:
    stripped = content.strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL)
    if match is None:
        return stripped
    return match.group(1).strip()


def _openai_message_text(message: dict[str, Any]) -> str:
    parsed = message.get("parsed")
    if isinstance(parsed, dict):
        return json.dumps(parsed, ensure_ascii=True)

    content = message.get("content", "")
    if isinstance(content, str):
        if content.strip():
            return content.strip()
    if isinstance(content, list):
        text = _stringify_content_blocks(content)
        if text:
            return text
    if isinstance(content, dict):
        content_text = content.get("text")
        if isinstance(content_text, str) and content_text.strip():
            return content_text.strip()
        content_json = content.get("json")
        if isinstance(content_json, dict):
            return json.dumps(content_json, ensure_ascii=True)

    function_call = message.get("function_call")
    if isinstance(function_call, dict):
        arguments = function_call.get("arguments")
        if isinstance(arguments, str) and arguments.strip():
            return arguments.strip()

    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            arguments = function.get("arguments")
            if isinstance(arguments, str) and arguments.strip():
                return arguments.strip()

    refusal = message.get("refusal")
    if isinstance(refusal, str) and refusal.strip():
        return refusal.strip()
    return ""


def _stringify_content_blocks(content: list[Any]) -> str:
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            if block.strip():
                parts.append(block.strip())
            continue
        if not isinstance(block, dict):
            continue

        text = block.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
            continue

        if block.get("type") == "text":
            value = block.get("text")
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
                continue

        if block.get("type") == "output_text":
            value = block.get("text")
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
                continue
            continue

        value = block.get("json")
        if isinstance(value, dict):
            parts.append(json.dumps(value, ensure_ascii=True))
            continue

        value = block.get("arguments")
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
            continue
    return "\n".join(parts).strip()


def _ensure_provider_success(provider_name: str, response: httpx.Response) -> None:
    if response.status_code < 400:
        return

    detail = _provider_error_detail(response)
    if response.status_code == 429:
        retry_after = response.headers.get("retry-after")
        retry_hint = f" Retry after {retry_after} seconds." if retry_after else ""
        raise ValueError(
            f"{provider_name} returned 429 Too Many Requests. This usually means the key hit a rate limit "
            f"or the account has no available quota.{retry_hint} {detail}".strip()
        )

    if response.status_code in {401, 403}:
        raise ValueError(
            f"{provider_name} rejected the request ({response.status_code}). Check the API key, model access, "
            f"and organization permissions. {detail}".strip()
        )

    raise ValueError(
        f"{provider_name} rejected the browser-agent request ({response.status_code}). {detail}".strip()
    )


def _provider_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()

    error_block = payload.get("error")
    if isinstance(error_block, dict):
        message = error_block.get("message")
        if isinstance(message, str):
            return message.strip()

    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail.strip()

    return response.text.strip()
