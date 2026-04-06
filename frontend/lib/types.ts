export type RunLogItem = {
  id: string;
  level: "info" | "success" | "warning" | "error";
  message: string;
  timestamp: string;
  metadata?: Record<string, unknown> | null;
};

export type InterventionAckStatus = "completed" | "failed" | "noop" | "rejected";
export type RecoveryState = "idle" | "recovering" | "needs_operator" | "operator_active";
export type StreamStatus = "idle" | "live" | "stale" | "unavailable";
export type SessionState = "live" | "goal_completed" | "ended";

export type InterventionAction =
  | "raw"
  | "pause"
  | "resume"
  | "operator_takeover"
  | "return_to_agent"
  | "note"
  | "stop"
  | "continue_goal"
  | "scroll"
  | "open_first_link"
  | "open"
  | "home"
  | "click"
  | "type"
  | "screenshot"
  | "wait"
  | "recover";

export type InterventionRecoveryStrategy = "retry_last_action";

export type InterventionCommandData = {
  goal?: string | null;
  stop_condition?: string | null;
  url?: string | null;
  selector?: string | null;
  text?: string | null;
  x?: number | null;
  y?: number | null;
  amount?: number | null;
  duration_ms?: number | null;
  strategy?: InterventionRecoveryStrategy | null;
  note?: string | null;
};

export type InterventionRequest = {
  type: "intervention";
  request_id?: string;
  lease_id?: string | null;
  sequence_number?: number | null;
  command?: string;
  action?: Exclude<InterventionAction, "raw">;
  data?: InterventionCommandData;
};

export type RecentIntervention = {
  command: string;
  response: string;
  timestamp: string;
  status?: InterventionAckStatus | null;
  action?: InterventionAction | null;
};

export type RunTelemetrySummary = {
  active_phase: string | null;
  active_phase_started_at: string | null;
  phase_durations_ms: Record<string, number>;
  control_sequence_number: number;
  duplicate_request_count: number;
  stale_intervention_rejections: number;
  lease_renewal_count: number;
  decision_count: number;
  avg_decision_latency_ms: number | null;
  last_decision_latency_ms: number | null;
  last_decision_action: string | null;
  last_decision_target: string | null;
  last_action_intent: string | null;
  last_resolved_selector: string | null;
  last_selector_strategy: string | null;
  last_fallback_depth: number | null;
  last_attempted_selectors: string[];
  last_submission_used: boolean | null;
  last_selected_result: string | null;
  recovery_count: number;
  last_recovery_mode: string | null;
  last_recovery_strategy: string | null;
  last_recovery_playbook: string | null;
  last_recovery_status: string | null;
  last_recovery_reason: string | null;
  total_budget_ms: number | null;
  remaining_budget_ms: number | null;
  recovery_reserve_ms: number | null;
  remaining_recovery_reserve_ms: number | null;
  phase_budgets_ms: Record<string, number>;
  phase_spent_ms: Record<string, number>;
  phase_remaining_ms: Record<string, number>;
  active_phase_budget_remaining_ms: number | null;
  stop_condition_checks: number;
  stop_condition_matches: number;
  last_stop_condition_status: "matched" | "not_matched" | "error" | null;
  last_stop_condition_reason: string | null;
  failure_counts: Record<string, number>;
  last_failure_category:
    | "action_failed"
    | "affordance_miss"
    | "budget_exhausted"
    | "hidden_element"
    | "model_error"
    | "navigation_mismatch"
    | "page_not_ready"
    | "timeout"
    | "unknown"
    | null;
  last_failure_message: string | null;
};

export type RunSnapshot = {
  mission_id: string;
  run_id: string;
  site_url: string;
  goal: string;
  stop_condition: string;
  credentials_hint: string | null;
  planner_provider: string | null;
  planner_model: string | null;
  execution_mode: "plan" | "browser_agent" | null;
  max_agent_steps: number | null;
  status: string;
  session_state: SessionState;
  goal_phase: number;
  current_step: number;
  total_steps: number;
  current_step_label: string;
  lease_id: string | null;
  lease_expires_at: string | null;
  last_heartbeat_at: string | null;
  heartbeat_interval_ms: number | null;
  sequence_number: number;
  logs: RunLogItem[];
  updated_at: string | null;
  last_intervention: string | null;
  recent_interventions: RecentIntervention[];
  stream_status: StreamStatus;
  stream_available: boolean;
  stream_issue: string | null;
  stream_age_seconds: number | null;
  latest_frame_at: string | null;
  session_expires_at: string | null;
  recovery_state: RecoveryState;
  recovery_attempts: number;
  last_agent_error: string | null;
  operator_handoff_reason: string | null;
  operator_handoff_source: string | null;
  operator_handoff_at: string | null;
  operator_note: string | null;
  telemetry: RunTelemetrySummary;
};

export type SocketMessage =
  | {
      type: "snapshot";
      payload: RunSnapshot;
    }
  | {
      type: "intervention_ack";
      message: string;
      status: InterventionAckStatus;
      request_id?: string | null;
      lease_id?: string | null;
      lease_expires_at?: string | null;
      sequence_number?: number | null;
      command?: string | null;
      action?: InterventionAction | null;
      queued?: boolean;
      replayed?: boolean;
      issued_at?: string | null;
    }
  | {
      type: "pong";
      timestamp: string;
      lease_id?: string | null;
      lease_expires_at?: string | null;
      sequence_number?: number | null;
    };

export type SocketControlMessage = InterventionRequest | { type: "ping" } | { type: "resync" };

export type MissionSummary = {
  id: string;
  site_url: string;
  goal: string;
  stop_condition: string;
  created_at: string;
  latest_run_id: string | null;
  latest_run_status: string | null;
  run_count: number;
};

export type MissionRunResponse = {
  mission_id: string;
  run_id: string;
  status: string;
};

export type RunSummary = {
  mission_id: string;
  telemetry?: RunTelemetrySummary;
};
