from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


PlannerProvider = Literal["heuristic", "openai", "anthropic"]
ExecutionMode = Literal["plan", "browser_agent"]
InterventionAckStatus = Literal["completed", "failed", "noop", "rejected"]
RecoveryState = Literal["idle", "recovering", "needs_operator", "operator_active"]
StreamStatus = Literal["idle", "live", "stale", "unavailable"]
SessionState = Literal["live", "goal_completed", "ended"]
RunFailureCategory = Literal[
    "action_failed",
    "affordance_miss",
    "budget_exhausted",
    "hidden_element",
    "model_error",
    "navigation_mismatch",
    "page_not_ready",
    "timeout",
    "unknown",
]
StopConditionStatus = Literal["matched", "not_matched", "error"]
InterventionAction = Literal[
    "pause",
    "resume",
    "operator_takeover",
    "return_to_agent",
    "note",
    "stop",
    "continue_goal",
    "scroll",
    "open_first_link",
    "open",
    "home",
    "click",
    "type",
    "screenshot",
    "wait",
    "recover",
]
NormalizedInterventionAction = Literal[
    "raw",
    "pause",
    "resume",
    "operator_takeover",
    "return_to_agent",
    "note",
    "stop",
    "continue_goal",
    "scroll",
    "open_first_link",
    "open",
    "home",
    "click",
    "type",
    "screenshot",
    "wait",
    "recover",
]
InterventionRecoveryStrategy = Literal["retry_last_action"]


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S UTC")


def format_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%H:%M:%S UTC")


def derive_intervention_status(response: str) -> InterventionAckStatus:
    lowered = response.strip().lower()
    if lowered.startswith("rejected:"):
        return "rejected"
    if lowered.startswith("failed:"):
        return "failed"
    if "ignored" in lowered or "not ready yet" in lowered or lowered.startswith("queued:"):
        return "noop"
    return "completed"


class RunInterventionSummary(BaseModel):
    command: str
    response: str
    timestamp: str
    status: InterventionAckStatus | None = None
    action: NormalizedInterventionAction | None = None


class DemoStartRequest(BaseModel):
    site_url: str = Field(..., min_length=4)
    goal: str = Field(..., min_length=12)
    stop_condition: str = ""
    credentials_hint: str | None = None


class DemoStartResponse(BaseModel):
    run_id: str
    status: str


class MissionCreateRequest(BaseModel):
    site_url: str = Field(..., min_length=4)
    goal: str = Field(..., min_length=12)
    stop_condition: str = ""


class MissionSummary(BaseModel):
    id: str
    site_url: str
    goal: str
    stop_condition: str
    created_at: datetime
    latest_run_id: str | None = None
    latest_run_status: str | None = None
    run_count: int = 0


class MissionRunResponse(BaseModel):
    mission_id: str
    run_id: str
    status: str


class MissionRunRequest(BaseModel):
    credentials_hint: str | None = None
    planner_provider: PlannerProvider | None = None
    planner_model: str | None = Field(default=None, min_length=1)
    planner_api_key: str | None = Field(default=None, min_length=8)
    execution_mode: ExecutionMode | None = None
    max_agent_steps: int | None = Field(default=None, ge=4, le=20)


class DiscoveryPageSummary(BaseModel):
    url: str
    title: str
    link_count: int
    form_count: int
    button_count: int
    affordance_count: int = 0


class DiscoveryResponse(BaseModel):
    mission_id: str
    site_url: str
    artifact_dir: str
    discovered_at: str
    total_pages: int
    total_links: int
    total_forms: int
    total_buttons: int
    total_affordances: int = 0
    pages: list[DiscoveryPageSummary]


class PlanStep(BaseModel):
    action: Literal["open", "navigate", "click", "fill", "observe", "assert"]
    target: str
    description: str


class PlanResponse(BaseModel):
    run_id: str
    provider: str
    model: str
    generated_at: str
    steps: list[PlanStep]


class RunTelemetrySummary(BaseModel):
    active_phase: str | None = None
    active_phase_started_at: str | None = None
    phase_durations_ms: dict[str, int] = Field(default_factory=dict)
    control_sequence_number: int = 0
    duplicate_request_count: int = 0
    stale_intervention_rejections: int = 0
    lease_renewal_count: int = 0
    decision_count: int = 0
    avg_decision_latency_ms: float | None = None
    last_decision_latency_ms: int | None = None
    last_decision_action: str | None = None
    last_decision_target: str | None = None
    last_action_intent: str | None = None
    last_resolved_selector: str | None = None
    last_selector_strategy: str | None = None
    last_fallback_depth: int | None = None
    last_attempted_selectors: list[str] = Field(default_factory=list)
    last_submission_used: bool | None = None
    last_selected_result: str | None = None
    recovery_count: int = 0
    last_recovery_mode: str | None = None
    last_recovery_strategy: str | None = None
    last_recovery_playbook: str | None = None
    last_recovery_status: str | None = None
    last_recovery_reason: str | None = None
    total_budget_ms: int | None = None
    remaining_budget_ms: int | None = None
    recovery_reserve_ms: int | None = None
    remaining_recovery_reserve_ms: int | None = None
    phase_budgets_ms: dict[str, int] = Field(default_factory=dict)
    phase_spent_ms: dict[str, int] = Field(default_factory=dict)
    phase_remaining_ms: dict[str, int] = Field(default_factory=dict)
    active_phase_budget_remaining_ms: int | None = None
    stop_condition_checks: int = 0
    stop_condition_matches: int = 0
    last_stop_condition_status: StopConditionStatus | None = None
    last_stop_condition_reason: str | None = None
    failure_counts: dict[str, int] = Field(default_factory=dict)
    last_failure_category: RunFailureCategory | None = None
    last_failure_message: str | None = None


class RunLogEntry(BaseModel):
    id: str
    level: Literal["info", "success", "warning", "error"]
    message: str
    timestamp: str
    metadata: dict[str, Any] | None = None


class RunSnapshot(BaseModel):
    mission_id: str
    run_id: str
    site_url: str
    goal: str
    stop_condition: str
    credentials_hint: str | None = None
    planner_provider: str | None = None
    planner_model: str | None = None
    execution_mode: ExecutionMode | None = None
    max_agent_steps: int | None = None
    status: str
    session_state: SessionState = "live"
    goal_phase: int = 1
    current_step: int
    total_steps: int
    current_step_label: str
    lease_id: str | None = None
    lease_expires_at: str | None = None
    last_heartbeat_at: str | None = None
    heartbeat_interval_ms: int | None = None
    sequence_number: int = 0
    logs: list[RunLogEntry]
    updated_at: str | None = None
    last_intervention: str | None = None
    recent_interventions: list[RunInterventionSummary] = Field(default_factory=list)
    stream_status: StreamStatus = "idle"
    stream_available: bool = False
    stream_issue: str | None = None
    stream_age_seconds: float | None = None
    latest_frame_at: str | None = None
    session_expires_at: str | None = None
    recovery_state: RecoveryState = "idle"
    recovery_attempts: int = 0
    last_agent_error: str | None = None
    operator_handoff_reason: str | None = None
    operator_handoff_source: str | None = None
    operator_handoff_at: str | None = None
    operator_note: str | None = None
    telemetry: RunTelemetrySummary = Field(default_factory=RunTelemetrySummary)


class InterventionCommandData(BaseModel):
    goal: str | None = Field(default=None, min_length=1)
    stop_condition: str | None = Field(default=None, min_length=1)
    url: str | None = Field(default=None, min_length=1)
    selector: str | None = Field(default=None, min_length=1)
    text: str | None = Field(default=None, min_length=1)
    x: int | None = Field(default=None, ge=0)
    y: int | None = Field(default=None, ge=0)
    amount: int | None = None
    duration_ms: int | None = Field(default=None, ge=1)
    strategy: InterventionRecoveryStrategy | None = None
    note: str | None = Field(default=None, min_length=1)


class NormalizedIntervention(BaseModel):
    action: NormalizedInterventionAction
    raw_command: str = Field(..., min_length=1)
    goal: str | None = None
    stop_condition: str | None = None
    url: str | None = None
    selector: str | None = None
    text: str | None = None
    x: int | None = None
    y: int | None = None
    amount: int | None = None
    duration_ms: int | None = None
    strategy: InterventionRecoveryStrategy | None = None
    note: str | None = None

    @model_validator(mode="after")
    def validate_action_fields(self) -> "NormalizedIntervention":
        if self.action == "raw":
            return self

        if self.action in {
            "pause",
            "resume",
            "operator_takeover",
            "return_to_agent",
            "stop",
            "open_first_link",
            "home",
            "screenshot",
        }:
            return self

        if self.action == "note":
            if not self.note:
                raise ValueError("Note actions require note text.")
            return self

        if self.action == "continue_goal":
            if not self.goal:
                raise ValueError("Continue-goal actions require a goal.")
            return self

        if self.action == "open":
            if not self.url:
                raise ValueError("Open actions require a url.")
            return self

        if self.action == "scroll":
            return self

        if self.action == "click":
            has_coordinates = self.x is not None or self.y is not None
            if has_coordinates and (self.x is None or self.y is None):
                raise ValueError("Click actions require both x and y when using coordinates.")
            if has_coordinates and self.selector:
                raise ValueError("Click actions must use coordinates or a selector, not both.")
            if not has_coordinates and not self.selector:
                raise ValueError("Click actions require coordinates or a selector.")
            return self

        if self.action == "type":
            if not self.selector or not self.text:
                raise ValueError("Type actions require both selector and text.")
            return self

        if self.action == "wait":
            if self.duration_ms is None:
                raise ValueError("Wait actions require duration_ms.")
            return self

        if self.action == "recover":
            self.strategy = self.strategy or "retry_last_action"
            return self

        return self

    def to_legacy_command(self) -> str:
        if self.action == "raw":
            return self.raw_command.strip()
        if self.action == "pause":
            return "pause"
        if self.action == "resume":
            return "resume"
        if self.action == "operator_takeover":
            if self.note:
                return f"operator takeover :: {self.note}"
            return "operator takeover"
        if self.action == "return_to_agent":
            if self.note:
                return f"return to agent :: {self.note}"
            return "return to agent"
        if self.action == "note":
            return f"note :: {self.note}"
        if self.action == "stop":
            return "stop"
        if self.action == "continue_goal":
            if self.stop_condition:
                return f"continue goal :: {self.goal} || {self.stop_condition}"
            return f"continue goal :: {self.goal}"
        if self.action == "scroll":
            if self.amount is None:
                return "scroll"
            return f"scroll {self.amount}"
        if self.action == "open_first_link":
            return "open first link"
        if self.action == "open":
            return f"open {self.url}"
        if self.action == "home":
            return "home"
        if self.action == "click":
            if self.selector:
                return f"click selector :: {self.selector}"
            return f"click {self.x} {self.y}"
        if self.action == "type":
            return f"type {self.selector} :: {self.text}"
        if self.action == "screenshot":
            return "screenshot"
        if self.action == "wait":
            return f"wait {self.duration_ms}ms"
        if self.action == "recover":
            return f"recover {self.strategy or 'retry_last_action'}"
        return self.raw_command.strip()

    @classmethod
    def from_structured(
        cls,
        *,
        action: InterventionAction,
        data: InterventionCommandData | None = None,
    ) -> "NormalizedIntervention":
        candidate = cls(
            action=action,
            raw_command=action,
            **(data.model_dump(exclude_none=True) if data is not None else {}),
        )
        return candidate.model_copy(update={"raw_command": candidate.to_legacy_command()})

    @classmethod
    def from_legacy_command(cls, command: str) -> "NormalizedIntervention":
        trimmed = command.strip()
        if not trimmed:
            raise ValueError("Intervention command is empty.")

        lowered = trimmed.lower()
        if lowered == "pause":
            return cls(action="pause", raw_command="pause")
        if lowered == "resume":
            return cls(action="resume", raw_command="resume")
        if lowered in {"operator takeover", "take over", "takeover"}:
            return cls(action="operator_takeover", raw_command="operator takeover")
        if lowered in {"return to agent", "resume agent", "return control"}:
            return cls(action="return_to_agent", raw_command="return to agent")
        if lowered == "stop":
            return cls(action="stop", raw_command="stop")
        operator_takeover_match = re.match(r"^operator\s+takeover\s*::\s*(.+)$", trimmed, flags=re.IGNORECASE)
        if operator_takeover_match is not None:
            note = operator_takeover_match.group(1).strip()
            return cls(action="operator_takeover", raw_command=trimmed, note=note).model_copy(
                update={"raw_command": f"operator takeover :: {note}"}
            )
        return_to_agent_match = re.match(r"^return\s+to\s+agent\s*::\s*(.+)$", trimmed, flags=re.IGNORECASE)
        if return_to_agent_match is not None:
            note = return_to_agent_match.group(1).strip()
            return cls(action="return_to_agent", raw_command=trimmed, note=note).model_copy(
                update={"raw_command": f"return to agent :: {note}"}
            )
        note_match = re.match(r"^note\s*::\s*(.+)$", trimmed, flags=re.IGNORECASE)
        if note_match is not None:
            note = note_match.group(1).strip()
            return cls(action="note", raw_command=trimmed, note=note).model_copy(
                update={"raw_command": f"note :: {note}"}
            )
        continue_goal_match = re.match(r"^continue\s+goal\s*::\s*(.+)$", trimmed, flags=re.IGNORECASE)
        if continue_goal_match is not None:
            body = continue_goal_match.group(1).strip()
            goal, separator, stop_condition = body.partition("||")
            parsed_goal = goal.strip()
            parsed_stop_condition = stop_condition.strip() if separator else None
            normalized_command = (
                f"continue goal :: {parsed_goal} || {parsed_stop_condition}"
                if parsed_stop_condition
                else f"continue goal :: {parsed_goal}"
            )
            return cls(
                action="continue_goal",
                raw_command=trimmed,
                goal=parsed_goal,
                stop_condition=parsed_stop_condition,
            ).model_copy(update={"raw_command": normalized_command})
        if lowered in {"scroll", "scroll down"}:
            return cls(action="scroll", raw_command="scroll")
        if lowered in {"open first link", "first link"}:
            return cls(action="open_first_link", raw_command="open first link")
        if lowered in {"home", "go home"}:
            return cls(action="home", raw_command="home")
        if lowered in {"screenshot", "capture"}:
            return cls(action="screenshot", raw_command="screenshot")

        scroll_match = re.match(r"^scroll(?:\s+down)?\s+(-?\d+)$", trimmed, flags=re.IGNORECASE)
        if scroll_match is not None:
            amount = int(scroll_match.group(1))
            return cls(
                action="scroll",
                raw_command=trimmed,
                amount=amount,
            ).model_copy(update={"raw_command": f"scroll {amount}"})

        open_match = re.match(r"^(?:open|navigate):\s*(.+)$", trimmed, flags=re.IGNORECASE)
        if open_match is not None:
            return cls(action="open", raw_command=trimmed, url=open_match.group(1).strip()).model_copy(
                update={"raw_command": f"open {open_match.group(1).strip()}"}
            )

        if lowered.startswith("open "):
            return cls(action="open", raw_command=trimmed, url=trimmed[5:].strip()).model_copy(
                update={"raw_command": trimmed}
            )

        click_selector_match = re.match(
            r"^click\s+selector\s*::\s*(.+)$",
            trimmed,
            flags=re.IGNORECASE,
        )
        if click_selector_match is not None:
            selector = click_selector_match.group(1).strip()
            return cls(action="click", raw_command=trimmed, selector=selector).model_copy(
                update={"raw_command": f"click selector :: {selector}"}
            )

        click_shorthand_match = re.match(r"^click:\s*(.+)$", trimmed, flags=re.IGNORECASE)
        if click_shorthand_match is not None:
            click_target = click_shorthand_match.group(1).strip()
            coordinates_match = re.match(r"^(\d+)\s*,?\s*(\d+)$", click_target)
            if coordinates_match is not None:
                x_pos = int(coordinates_match.group(1))
                y_pos = int(coordinates_match.group(2))
                return cls(action="click", raw_command=trimmed, x=x_pos, y=y_pos).model_copy(
                    update={"raw_command": f"click {x_pos} {y_pos}"}
                )
            return cls(action="click", raw_command=trimmed, selector=click_target).model_copy(
                update={"raw_command": f"click selector :: {click_target}"}
            )

        click_coordinates_match = re.match(
            r"^click\s+(\d+)\s*,?\s*(\d+)$",
            trimmed,
            flags=re.IGNORECASE,
        )
        if click_coordinates_match is not None:
            x_pos = int(click_coordinates_match.group(1))
            y_pos = int(click_coordinates_match.group(2))
            return cls(action="click", raw_command=trimmed, x=x_pos, y=y_pos).model_copy(
                update={"raw_command": f"click {x_pos} {y_pos}"}
            )

        type_command = cls._parse_type_legacy_command(trimmed)
        if type_command is not None:
            return type_command

        wait_match = re.match(r"^wait(?:\s+|:\s*)(.+)$", trimmed, flags=re.IGNORECASE)
        if wait_match is not None:
            duration_ms = cls._parse_duration_to_ms(wait_match.group(1).strip())
            return cls(action="wait", raw_command=trimmed, duration_ms=duration_ms).model_copy(
                update={"raw_command": f"wait {duration_ms}ms"}
            )

        recover_match = re.match(r"^recover(?:\s+|:\s*)(.+)$", trimmed, flags=re.IGNORECASE)
        if recover_match is not None:
            strategy = cls._normalize_recovery_strategy(recover_match.group(1).strip())
            return cls(action="recover", raw_command=trimmed, strategy=strategy).model_copy(
                update={"raw_command": f"recover {strategy}"}
            )

        return cls(action="raw", raw_command=trimmed)

    @classmethod
    def _parse_type_legacy_command(cls, command: str) -> "NormalizedIntervention | None":
        stripped = command.strip()
        if stripped.lower().startswith("type "):
            body = stripped[5:].strip()
            selector, separator, text_value = body.partition("::")
            if separator and selector.strip() and text_value.strip():
                selector = selector.strip()
                text_value = text_value.strip()
                return cls(action="type", raw_command=stripped, selector=selector, text=text_value).model_copy(
                    update={"raw_command": f"type {selector} :: {text_value}"}
                )

        if stripped.lower().startswith("type:"):
            body = stripped[5:].strip()
            selector, separator, text_value = body.partition(":")
            if separator and selector.strip() and text_value.strip():
                selector = selector.strip()
                text_value = text_value.strip()
                return cls(action="type", raw_command=stripped, selector=selector, text=text_value).model_copy(
                    update={"raw_command": f"type {selector} :: {text_value}"}
                )

        return None

    @staticmethod
    def _normalize_recovery_strategy(value: str) -> InterventionRecoveryStrategy:
        normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
        if normalized in {"retry", "retry_last_action"}:
            return "retry_last_action"
        raise ValueError("Recover actions currently support only retry_last_action.")

    @staticmethod
    def _parse_duration_to_ms(value: str) -> int:
        match = re.match(r"^(\d+)\s*(ms|s)?$", value.strip(), flags=re.IGNORECASE)
        if match is None:
            raise ValueError("Wait actions require a duration like '1500ms' or '2s'.")

        amount = int(match.group(1))
        unit = (match.group(2) or "ms").lower()
        if unit == "s":
            return amount * 1000
        return amount


class InterventionMessage(BaseModel):
    type: Literal["intervention"]
    request_id: str | None = None
    lease_id: str | None = None
    sequence_number: int | None = None
    command: str | None = Field(default=None, min_length=1)
    action: InterventionAction | None = None
    data: InterventionCommandData | None = None

    @model_validator(mode="after")
    def validate_message_shape(self) -> "InterventionMessage":
        if bool(self.command) == bool(self.action):
            raise ValueError("Provide either a legacy command or a structured action.")
        if self.action is not None:
            NormalizedIntervention.from_structured(action=self.action, data=self.data)
        return self

    def to_normalized_intervention(self) -> NormalizedIntervention:
        if self.command is not None:
            return NormalizedIntervention.from_legacy_command(self.command)
        if self.action is None:
            raise ValueError("Structured intervention messages require an action.")
        return NormalizedIntervention.from_structured(action=self.action, data=self.data)


class SnapshotEnvelope(BaseModel):
    type: Literal["snapshot"] = "snapshot"
    payload: RunSnapshot


class InterventionAck(BaseModel):
    type: Literal["intervention_ack"] = "intervention_ack"
    message: str
    status: InterventionAckStatus = "completed"
    request_id: str | None = None
    lease_id: str | None = None
    lease_expires_at: str | None = None
    sequence_number: int | None = None
    command: str | None = None
    action: NormalizedInterventionAction | None = None
    queued: bool = False
    replayed: bool = False
    issued_at: str = Field(default_factory=utc_timestamp)


class PongEnvelope(BaseModel):
    type: Literal["pong"] = "pong"
    timestamp: str = Field(default_factory=utc_timestamp)
    lease_id: str | None = None
    lease_expires_at: str | None = None
    sequence_number: int | None = None


class RunLogsResponse(BaseModel):
    run_id: str
    entries: list[RunLogEntry]


class RunStepSummary(BaseModel):
    step_index: int
    description: str
    status: str
    screenshot_url: str | None = None


class RunSummaryResponse(BaseModel):
    run_id: str
    mission_id: str
    site_url: str
    goal: str
    stop_condition: str
    status: str
    current_step: int
    total_steps: int
    current_step_label: str
    planner_provider: str | None = None
    planner_model: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    duration_seconds: float | None = None
    screenshots: list[str]
    errors: list[str]
    logs: list[RunLogEntry]
    interventions: list[RunInterventionSummary]
    steps: list[RunStepSummary]
    telemetry: RunTelemetrySummary = Field(default_factory=RunTelemetrySummary)
