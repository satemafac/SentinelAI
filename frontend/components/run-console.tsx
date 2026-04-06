"use client";

import { startTransition, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AgentLog } from "@/components/agent-log/agent-log";
import { BrowserViewer } from "@/components/browser-viewer/browser-viewer";
import { InterventionInput } from "@/components/intervention-input/intervention-input";
import { loadSavedAgentConfig } from "@/lib/agent-config";
import {
  clampMaxAgentSteps,
  DEFAULT_MAX_AGENT_STEPS,
  MAX_MAX_AGENT_STEPS,
  MIN_MAX_AGENT_STEPS,
} from "@/lib/agent-settings";
import { formatApiError, getApiBase, getWsBase } from "@/lib/runtime";
import type {
  InterventionRequest,
  MissionRunResponse,
  RecentIntervention,
  RunSnapshot,
  RunSummary,
  SocketControlMessage,
  SocketMessage,
} from "@/lib/types";

type RunConsoleProps = {
  runId: string;
};

type ConnectionState = "connecting" | "live" | "degraded" | "offline";
type LeaseState = "unknown" | "live" | "expiring" | "stale";

type PendingIntervention = {
  requestId: string;
  label: string;
};

const STATUS_STYLES: Record<string, { bg: string; color: string; icon: string }> = {
  queued: { bg: "rgba(0,104,255,0.12)", color: "var(--accent-strong)", icon: "●" },
  running: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", icon: "●" },
  paused: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", icon: "●" },
  stopped: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", icon: "●" },
  completed: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", icon: "●" },
  failed: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", icon: "●" },
};

const CONNECTION_STYLES: Record<ConnectionState, { bg: string; color: string; label: string }> = {
  connecting: { bg: "rgba(0,104,255,0.12)", color: "var(--accent-strong)", label: "Connecting" },
  live: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Live" },
  degraded: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", label: "Degraded" },
  offline: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", label: "Offline" },
};

const STREAM_STYLES: Record<string, { bg: string; color: string; label: string }> = {
  idle: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Preview idle" },
  live: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Preview live" },
  stale: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", label: "Preview stale" },
  unavailable: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", label: "Preview unavailable" },
};

const SESSION_STYLES: Record<string, { bg: string; color: string; label: string }> = {
  live: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Session live" },
  goal_completed: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Goal complete / Live" },
  ended: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Session ended" },
};

const RECOVERY_STYLES: Record<string, { bg: string; color: string; label: string }> = {
  idle: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Recovery idle" },
  recovering: { bg: "rgba(0,104,255,0.12)", color: "var(--accent-strong)", label: "Auto-recovering" },
  needs_operator: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", label: "Needs operator" },
  operator_active: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", label: "Operator active" },
};

const LEASE_STYLES: Record<LeaseState, { bg: string; color: string; label: string }> = {
  unknown: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Lease unknown" },
  live: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Lease live" },
  expiring: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", label: "Lease expiring" },
  stale: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", label: "Lease stale" },
};

const DEFAULT_TELEMETRY: RunSnapshot["telemetry"] = {
  active_phase: null,
  active_phase_started_at: null,
  phase_durations_ms: {},
  control_sequence_number: 0,
  duplicate_request_count: 0,
  stale_intervention_rejections: 0,
  lease_renewal_count: 0,
  decision_count: 0,
  avg_decision_latency_ms: null,
  last_decision_latency_ms: null,
  last_decision_action: null,
  last_decision_target: null,
  last_action_intent: null,
  last_resolved_selector: null,
  last_selector_strategy: null,
  last_fallback_depth: null,
  last_attempted_selectors: [],
  last_submission_used: null,
  last_selected_result: null,
  recovery_count: 0,
  last_recovery_mode: null,
  last_recovery_strategy: null,
  last_recovery_playbook: null,
  last_recovery_status: null,
  last_recovery_reason: null,
  total_budget_ms: null,
  remaining_budget_ms: null,
  recovery_reserve_ms: null,
  remaining_recovery_reserve_ms: null,
  phase_budgets_ms: {},
  phase_spent_ms: {},
  phase_remaining_ms: {},
  active_phase_budget_remaining_ms: null,
  stop_condition_checks: 0,
  stop_condition_matches: 0,
  last_stop_condition_status: null,
  last_stop_condition_reason: null,
  failure_counts: {},
  last_failure_category: null,
  last_failure_message: null,
};

function normalizeSnapshot(snapshot: RunSnapshot): RunSnapshot {
  return {
    ...snapshot,
    telemetry: {
      ...DEFAULT_TELEMETRY,
      ...(snapshot.telemetry ?? {}),
      phase_durations_ms: snapshot.telemetry?.phase_durations_ms ?? {},
      failure_counts: snapshot.telemetry?.failure_counts ?? {},
      last_attempted_selectors: snapshot.telemetry?.last_attempted_selectors ?? [],
      phase_budgets_ms: snapshot.telemetry?.phase_budgets_ms ?? {},
      phase_spent_ms: snapshot.telemetry?.phase_spent_ms ?? {},
      phase_remaining_ms: snapshot.telemetry?.phase_remaining_ms ?? {},
    },
  };
}

function buildInitialSnapshot(runId: string): RunSnapshot {
  return {
    mission_id: "",
    run_id: runId,
    site_url: "Loading...",
    goal: "Connecting to the backend runner...",
    stop_condition: "",
    credentials_hint: null,
    planner_provider: null,
    planner_model: null,
    execution_mode: null,
    max_agent_steps: null,
    status: "queued",
    session_state: "live",
    goal_phase: 1,
    current_step: 0,
    total_steps: 4,
    current_step_label: "Waiting for the runner",
    lease_id: null,
    lease_expires_at: null,
    last_heartbeat_at: null,
    heartbeat_interval_ms: null,
    sequence_number: 0,
    logs: [],
    updated_at: null,
    last_intervention: null,
    recent_interventions: [],
    stream_status: "idle",
    stream_available: false,
    stream_issue: null,
    stream_age_seconds: null,
    latest_frame_at: null,
    session_expires_at: null,
    recovery_state: "idle",
    recovery_attempts: 0,
    last_agent_error: null,
    operator_handoff_reason: null,
    operator_handoff_source: null,
    operator_handoff_at: null,
    operator_note: null,
    telemetry: { ...DEFAULT_TELEMETRY },
  };
}

function buildRequestId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `rq-${Date.now()}-${Math.floor(Math.random() * 100_000)}`;
}

function parseTimestampMs(value: string | null | undefined) {
  if (!value) {
    return null;
  }

  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? null : parsed;
}

function describeIntervention(request: InterventionRequest) {
  if (request.command?.trim()) {
    return request.command.trim();
  }

  if (!request.action) {
    return "unnamed command";
  }

  const data = request.data ?? {};
  switch (request.action) {
    case "click":
      if (data.selector) {
        return `click ${data.selector}`;
      }
      if (typeof data.x === "number" && typeof data.y === "number") {
        return `click ${data.x}, ${data.y}`;
      }
      return "click";
    case "open":
      return `open ${data.url ?? ""}`.trim();
    case "type":
      return `type ${data.selector ?? ""}`.trim();
    case "wait":
      return `wait ${data.duration_ms ?? ""}ms`.trim();
    case "note":
      return `note: ${data.note ?? ""}`.trim();
    case "operator_takeover":
      return data.note ? `take control: ${data.note}` : "take control";
    case "return_to_agent":
      return data.note ? `return to agent: ${data.note}` : "return to agent";
    case "recover":
      return `recover ${data.strategy ?? "retry_last_action"}`;
    case "scroll":
      return typeof data.amount === "number" ? `scroll ${data.amount}` : "scroll";
    case "continue_goal":
      return `continue goal: ${data.goal ?? ""}`.trim();
    case "open_first_link":
      return "open first link";
    default:
      return request.action.replaceAll("_", " ");
  }
}

function formatAckFeedback(payload: Extract<SocketMessage, { type: "intervention_ack" }>) {
  const prefix =
    payload.status === "failed"
      ? "Failed"
      : payload.status === "rejected"
        ? "Rejected"
        : payload.status === "noop"
          ? "Noted"
          : "Applied";
  return `${prefix}: ${payload.message}${payload.queued ? " (queued behind the current browser action)" : ""}${payload.replayed ? " (replayed from the control cache)" : ""}`;
}

function InterventionHistoryPanel({
  items,
  pendingItems,
}: {
  items: RecentIntervention[];
  pendingItems: PendingIntervention[];
}) {
  const displayItems = [...items].reverse();

  return (
    <section className="panel flex h-full min-h-[18rem] flex-col overflow-hidden lg:min-h-0">
      <div className="border-b border-black/5 px-4 py-3 sm:px-5">
        <p className="eyebrow">Control History</p>
        <p className="mt-1 text-sm text-muted">
          Manual commands and their latest outcomes. Pending requests stay pinned on top.
        </p>
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-4">
        {pendingItems.map((item) => (
          <article
            key={item.requestId}
            className="rounded-2xl border border-[rgba(0,104,255,0.12)] bg-[rgba(0,104,255,0.06)] px-3 py-3"
          >
            <div className="flex items-center justify-between gap-3">
              <span className="status-pill bg-[rgba(0,104,255,0.12)] text-[var(--accent-strong)]">
                pending
              </span>
              <span className="font-mono text-xs text-muted">awaiting ack</span>
            </div>
            <p className="mt-3 font-mono text-sm text-foreground">{item.label}</p>
          </article>
        ))}

        {displayItems.map((item, index) => {
          const tone =
            item.status === "failed"
              ? { bg: "rgba(181,60,41,0.12)", color: "var(--danger)" }
              : item.status === "rejected"
                ? { bg: "rgba(181,60,41,0.12)", color: "var(--danger)" }
                : item.status === "noop"
                  ? { bg: "rgba(184,108,17,0.12)", color: "var(--warning)" }
                  : { bg: "rgba(13,138,96,0.12)", color: "var(--success)" };

          return (
            <article
              key={`${item.timestamp}-${item.command}-${index}`}
              className="rounded-2xl border border-black/5 bg-white/70 px-3 py-3"
            >
              <div className="flex items-center justify-between gap-3">
                <span className="status-pill" style={{ backgroundColor: tone.bg, color: tone.color }}>
                  {item.status ?? "completed"}
                </span>
                <time className="font-mono text-xs text-muted">{item.timestamp}</time>
              </div>
              <p className="mt-3 font-mono text-sm text-foreground">{item.command}</p>
              <p className="mt-2 text-sm leading-6 text-muted">{item.response}</p>
            </article>
          );
        })}

        {!pendingItems.length && !displayItems.length ? (
          <p className="text-sm text-muted">No live interventions yet.</p>
        ) : null}
      </div>
    </section>
  );
}

export function RunConsole({ runId }: RunConsoleProps) {
  const router = useRouter();
  const [snapshot, setSnapshot] = useState<RunSnapshot>(() => buildInitialSnapshot(runId));
  const [connectionState, setConnectionState] = useState<ConnectionState>("connecting");
  const [lastFeedback, setLastFeedback] = useState<string | null>(null);
  const [launchFeedback, setLaunchFeedback] = useState<string | null>(null);
  const [isRerunning, setIsRerunning] = useState(false);
  const [pendingRequests, setPendingRequests] = useState<PendingIntervention[]>([]);
  const [rerunBudgetSteps, setRerunBudgetSteps] = useState(DEFAULT_MAX_AGENT_STEPS);
  const [rerunBudgetTouched, setRerunBudgetTouched] = useState(false);
  const socketRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const pingTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef(0);
  const lastPongAtRef = useRef(Date.now());
  const allowReconnectRef = useRef(true);
  const latestSequenceRef = useRef(0);

  const apiBase = useMemo(() => getApiBase(), []);
  const wsBase = useMemo(() => getWsBase(), []);

  const syncSnapshot = useEffectEvent((nextSnapshot: RunSnapshot) => {
    const normalized = normalizeSnapshot(nextSnapshot);
    if (normalized.sequence_number < latestSequenceRef.current) {
      return;
    }
    latestSequenceRef.current = normalized.sequence_number;
    startTransition(() => {
      setSnapshot((currentSnapshot) => ({
        ...normalized,
        mission_id: normalized.mission_id ?? currentSnapshot.mission_id ?? "",
      }));
    });
  });

  const fetchSnapshot = useEffectEvent(async () => {
    try {
      const response = await fetch(`${apiBase}/api/runs/${runId}`, {
        cache: "no-store",
      });

      if (!response.ok) {
        return;
      }

      const data = (await response.json()) as RunSnapshot;
      syncSnapshot(data);
    } catch {
      setConnectionState("offline");
    }
  });

  async function resolveMissionId() {
    if (snapshot.mission_id) {
      return snapshot.mission_id;
    }

    try {
      const response = await fetch(`${apiBase}/api/runs/${runId}/summary`, {
        cache: "no-store",
      });

      if (!response.ok) {
        return "";
      }

      const summary = (await response.json()) as RunSummary;
      if (!summary.mission_id) {
        return "";
      }

      startTransition(() => {
        setSnapshot((currentSnapshot) => ({
          ...currentSnapshot,
          mission_id: summary.mission_id,
        }));
      });
      return summary.mission_id;
    } catch {
      return "";
    }
  }

  const scheduleReconnect = useEffectEvent(() => {
    if (!allowReconnectRef.current || reconnectTimerRef.current !== null) {
      return;
    }

    const delayMs = Math.min(10_000, 500 * 2 ** reconnectAttemptRef.current);
    reconnectAttemptRef.current += 1;
    setConnectionState("connecting");
    reconnectTimerRef.current = window.setTimeout(() => {
      reconnectTimerRef.current = null;
      void fetchSnapshot();
      connectSocket();
    }, delayMs);
  });

  const handleSocketMessage = useEffectEvent((payload: SocketMessage) => {
    if (payload.type === "snapshot") {
      lastPongAtRef.current = Date.now();
      setConnectionState("live");
      syncSnapshot(payload.payload);
      return;
    }

    if (payload.type === "pong") {
      lastPongAtRef.current = Date.now();
      setConnectionState("live");
      if (payload.sequence_number !== undefined || payload.lease_id !== undefined || payload.lease_expires_at !== undefined) {
        startTransition(() => {
          setSnapshot((currentSnapshot) => {
            const nextSequence = payload.sequence_number ?? currentSnapshot.sequence_number;
            if (nextSequence < currentSnapshot.sequence_number) {
              return currentSnapshot;
            }
            latestSequenceRef.current = Math.max(latestSequenceRef.current, nextSequence);
            return {
              ...currentSnapshot,
              sequence_number: nextSequence,
              lease_id: payload.lease_id ?? currentSnapshot.lease_id,
              lease_expires_at: payload.lease_expires_at ?? currentSnapshot.lease_expires_at,
              last_heartbeat_at: new Date().toISOString(),
            };
          });
        });
      }
      return;
    }

    if (payload.request_id) {
      setPendingRequests((currentItems) =>
        currentItems.filter((item) => item.requestId !== payload.request_id),
      );
    }
    if (payload.sequence_number !== undefined || payload.lease_id !== undefined || payload.lease_expires_at !== undefined) {
      startTransition(() => {
        setSnapshot((currentSnapshot) => {
          const nextSequence = payload.sequence_number ?? currentSnapshot.sequence_number;
          if (nextSequence < currentSnapshot.sequence_number) {
            return currentSnapshot;
          }
          latestSequenceRef.current = Math.max(latestSequenceRef.current, nextSequence);
          return {
            ...currentSnapshot,
            sequence_number: nextSequence,
            lease_id: payload.lease_id ?? currentSnapshot.lease_id,
            lease_expires_at: payload.lease_expires_at ?? currentSnapshot.lease_expires_at,
          };
        });
      });
    }
    setLastFeedback(formatAckFeedback(payload));
  });

  const connectSocket = useEffectEvent(() => {
    if (!allowReconnectRef.current) {
      return;
    }

    setConnectionState((currentState) => (currentState === "offline" ? "connecting" : currentState));
    const socket = new WebSocket(`${wsBase}/ws/${runId}`);
    socketRef.current = socket;

    socket.onopen = () => {
      reconnectAttemptRef.current = 0;
      lastPongAtRef.current = Date.now();
      setConnectionState("live");
      const controlMessage: SocketControlMessage = { type: "resync" };
      socket.send(JSON.stringify(controlMessage));
    };

    socket.onclose = () => {
      if (socketRef.current === socket) {
        socketRef.current = null;
      }
      if (!allowReconnectRef.current) {
        return;
      }
      setConnectionState("connecting");
      scheduleReconnect();
    };

    socket.onerror = () => {
      setConnectionState("offline");
    };

    socket.onmessage = (event) => {
      const payload = JSON.parse(event.data) as SocketMessage;
      handleSocketMessage(payload);
    };
  });

  useEffect(() => {
    setRerunBudgetSteps(DEFAULT_MAX_AGENT_STEPS);
    setRerunBudgetTouched(false);
    latestSequenceRef.current = 0;
  }, [runId]);

  useEffect(() => {
    if (snapshot.execution_mode !== "browser_agent" || rerunBudgetTouched) {
      return;
    }

    const savedAgentConfig = loadSavedAgentConfig();
    const nextBudget =
      snapshot.max_agent_steps ??
      (savedAgentConfig?.customMaxAgentSteps ? savedAgentConfig.maxAgentSteps : DEFAULT_MAX_AGENT_STEPS);
    setRerunBudgetSteps(clampMaxAgentSteps(nextBudget));
  }, [rerunBudgetTouched, snapshot.execution_mode, snapshot.max_agent_steps]);

  useEffect(() => {
    allowReconnectRef.current = true;
    void fetchSnapshot();
    connectSocket();

    pingTimerRef.current = window.setInterval(() => {
      const socket = socketRef.current;
      if (socket?.readyState === WebSocket.OPEN) {
        const controlMessage: SocketControlMessage = { type: "ping" };
        socket.send(JSON.stringify(controlMessage));
        if (Date.now() - lastPongAtRef.current > 25_000) {
          setConnectionState("degraded");
        }
        return;
      }

      if (allowReconnectRef.current) {
        scheduleReconnect();
      }
    }, 10_000);

    return () => {
      allowReconnectRef.current = false;
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
      }
      if (pingTimerRef.current !== null) {
        window.clearInterval(pingTimerRef.current);
      }
      reconnectTimerRef.current = null;
      pingTimerRef.current = null;
      socketRef.current?.close();
      socketRef.current = null;
    };
  }, [apiBase, runId, wsBase]);

  async function sendCommand(request: InterventionRequest) {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      setLastFeedback("The live socket is offline. Reconnect before sending.");
      return;
    }

    const requestId = request.request_id ?? buildRequestId();
    const nextRequest: InterventionRequest = {
      ...request,
      request_id: requestId,
      lease_id: request.lease_id ?? snapshot.lease_id,
      sequence_number: request.sequence_number ?? snapshot.sequence_number,
    };
    const label = describeIntervention(nextRequest);
    setPendingRequests((currentItems) => [...currentItems, { requestId, label }].slice(-8));
    setLastFeedback(`Queued: ${label}`);
    socket.send(JSON.stringify(nextRequest satisfies SocketControlMessage));
  }

  async function handleRerun() {
    const missionId = await resolveMissionId();
    if (!missionId) {
      setLaunchFeedback(
        "This run is missing its mission reference from the live snapshot. Refresh the page or restart the backend, then try again.",
      );
      return;
    }

    const savedAgentConfig = loadSavedAgentConfig();
    const rerunProvider = snapshot.planner_provider ?? "heuristic";
    const rerunMode =
      snapshot.execution_mode ?? (rerunProvider === "heuristic" ? "plan" : "browser_agent");
    const rerunModel =
      rerunProvider === "heuristic"
        ? null
        : snapshot.planner_model?.trim() || savedAgentConfig?.plannerModel.trim() || null;
    const rerunApiKey =
      rerunProvider === "heuristic"
        ? null
        : savedAgentConfig?.plannerProvider === rerunProvider && savedAgentConfig.plannerApiKey.trim()
          ? savedAgentConfig.plannerApiKey.trim()
          : null;
    const rerunCredentialsHint = snapshot.credentials_hint?.trim() || savedAgentConfig?.credentialsHint.trim() || null;
    const rerunMaxAgentSteps =
      rerunMode === "browser_agent"
        ? clampMaxAgentSteps(rerunBudgetSteps)
        : null;

    if (rerunProvider !== "heuristic" && (!rerunModel || !rerunApiKey)) {
      setLaunchFeedback(
        `This run used ${rerunProvider}${rerunModel ? ` / ${rerunModel}` : ""}. Save a matching model and API key in New Mission before rerunning it here.`,
      );
      return;
    }

    setIsRerunning(true);
    setLaunchFeedback(null);

    try {
      const response = await fetch(`${apiBase}/api/missions/${missionId}/runs`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          credentials_hint: rerunCredentialsHint,
          planner_provider: rerunProvider,
          planner_model: rerunModel,
          planner_api_key: rerunApiKey,
          execution_mode: rerunMode,
          max_agent_steps: rerunMaxAgentSteps,
        }),
      });

      if (!response.ok) {
        const payload = (await response.json().catch(() => null)) as { detail?: string } | null;
        throw new Error(payload?.detail ?? "The mission could not be started again.");
      }

      const payload = (await response.json()) as MissionRunResponse;
      startTransition(() => {
        router.push(`/run/${payload.run_id}`);
      });
    } catch (error) {
      setLaunchFeedback(formatApiError(error, "The mission could not be started again.", apiBase));
      setIsRerunning(false);
    }
  }

  const statusTone = STATUS_STYLES[snapshot.status] ?? STATUS_STYLES.queued;
  const connectionTone = CONNECTION_STYLES[connectionState];
  const streamTone = STREAM_STYLES[snapshot.stream_status] ?? STREAM_STYLES.idle;
  const sessionTone = SESSION_STYLES[snapshot.session_state] ?? SESSION_STYLES.live;
  const recoveryTone = RECOVERY_STYLES[snapshot.recovery_state] ?? RECOVERY_STYLES.idle;
  const isGoalCompletedLive = snapshot.status === "completed" && snapshot.session_state === "goal_completed";
  const isFinished = ["completed", "failed", "stopped"].includes(snapshot.status);
  const isBrowserAgent = snapshot.execution_mode === "browser_agent";
  const browserAgentDecisionCount =
    snapshot.current_step > 0 ? `${snapshot.current_step} decision${snapshot.current_step === 1 ? "" : "s"}` : null;
  const operatorStateActive =
    snapshot.recovery_state === "needs_operator" || snapshot.recovery_state === "operator_active";
  const progressLabel = isBrowserAgent
    ? isGoalCompletedLive
      ? `Goal ${snapshot.goal_phase} completed in ${snapshot.current_step} decision${snapshot.current_step === 1 ? "" : "s"}`
      : snapshot.status === "completed"
        ? `Completed in ${snapshot.current_step} decision${snapshot.current_step === 1 ? "" : "s"}`
        : snapshot.status === "stopped"
          ? `Stopped after ${snapshot.current_step} decision${snapshot.current_step === 1 ? "" : "s"}`
          : snapshot.status === "failed"
            ? `Blocked after ${snapshot.current_step} decision${snapshot.current_step === 1 ? "" : "s"}`
            : snapshot.current_step > 0
              ? `Decision ${snapshot.current_step}`
              : "Waiting for decisions"
    : isGoalCompletedLive
      ? `Goal ${snapshot.goal_phase} completed`
      : snapshot.status === "stopped"
        ? `Step ${snapshot.current_step}/${snapshot.total_steps} stopped`
        : snapshot.status === "failed"
          ? `Step ${snapshot.current_step}/${snapshot.total_steps} failed`
          : snapshot.total_steps > 0
            ? `Step ${snapshot.current_step}/${snapshot.total_steps}`
            : "Waiting for steps";
  const plannerLabel = snapshot.planner_provider
    ? snapshot.planner_model
      ? `${snapshot.planner_provider} / ${snapshot.planner_model}`
      : snapshot.planner_provider
    : "not planned yet";
  const usesHeuristicPlanner = (snapshot.planner_provider ?? "").toLowerCase() === "heuristic";
  const executionModeLabel =
    snapshot.execution_mode === "browser_agent" ? "general browser agent" : "deterministic runner";
  const decisionBudgetLabel =
    snapshot.execution_mode === "browser_agent" && snapshot.max_agent_steps !== null
      ? `${snapshot.max_agent_steps} decisions`
      : null;
  const rerunLabel = isFinished ? "Run again" : "Start another run";
  const feedbackText =
    lastFeedback ??
    (pendingRequests.length
      ? `Waiting on ${pendingRequests.length} live command${pendingRequests.length === 1 ? "" : "s"}.`
      : "Commands go straight to the live socket.");
  const telemetry = snapshot.telemetry ?? DEFAULT_TELEMETRY;
  const avgDecisionLatency =
    telemetry.avg_decision_latency_ms !== null ? `${telemetry.avg_decision_latency_ms.toFixed(0)}ms` : null;
  const formatBudget = (value: number | null) =>
    value === null ? null : value >= 1000 ? `${(value / 1000).toFixed(value >= 10_000 ? 0 : 1)}s` : `${value}ms`;
  const remainingBudget =
    telemetry.remaining_budget_ms !== null && telemetry.total_budget_ms !== null
      ? `${formatBudget(telemetry.remaining_budget_ms)} / ${formatBudget(telemetry.total_budget_ms)}`
      : null;
  const recoveryReserve = formatBudget(telemetry.remaining_recovery_reserve_ms);
  const activePhaseBudget = formatBudget(telemetry.active_phase_budget_remaining_ms);
  const phaseSummary = telemetry.active_phase
    ? `${telemetry.active_phase} now`
    : Object.entries(telemetry.phase_durations_ms)
        .map(([phase, duration]) => `${phase} ${Math.max(0, Math.round(duration / 1000))}s`)
        .join(" • ");
  const leaseExpiryMs = parseTimestampMs(snapshot.lease_expires_at);
  const leaseMsRemaining = leaseExpiryMs === null ? null : leaseExpiryMs - Date.now();
  const leaseState: LeaseState =
    snapshot.lease_id === null || leaseMsRemaining === null
      ? "unknown"
      : leaseMsRemaining <= 0
        ? "stale"
        : leaseMsRemaining <= Math.max(5_000, (snapshot.heartbeat_interval_ms ?? 10_000) * 1.5)
          ? "expiring"
          : "live";
  const leaseTone = LEASE_STYLES[leaseState];
  const leaseLabel =
    leaseMsRemaining === null
      ? null
      : leaseMsRemaining <= 0
        ? "expired"
        : `${Math.ceil(leaseMsRemaining / 1000)}s left`;

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-[112rem] flex-col px-5 py-6 sm:px-8 lg:px-10">
      <section className="panel mb-5 overflow-hidden px-5 py-5 sm:px-6">
        <div className="grid gap-5 xl:grid-cols-[minmax(0,1.45fr)_minmax(24rem,0.92fr)] xl:items-start">
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2">
              <div
                className="status-pill"
                style={{ backgroundColor: statusTone.bg, color: statusTone.color }}
              >
                <span>{statusTone.icon}</span>
                {snapshot.status.toUpperCase()}
              </div>
              <div
                className="status-pill"
                style={{ backgroundColor: connectionTone.bg, color: connectionTone.color }}
              >
                <span>•</span>
                {connectionTone.label}
              </div>
              <div
                className="status-pill"
                style={{ backgroundColor: streamTone.bg, color: streamTone.color }}
              >
                <span>•</span>
                {streamTone.label}
              </div>
              <div
                className="status-pill"
                style={{ backgroundColor: sessionTone.bg, color: sessionTone.color }}
              >
                <span>•</span>
                {sessionTone.label}
              </div>
              <div
                className="status-pill"
                style={{ backgroundColor: recoveryTone.bg, color: recoveryTone.color }}
              >
                <span>•</span>
                {recoveryTone.label}
              </div>
              <div
                className="status-pill"
                style={{ backgroundColor: leaseTone.bg, color: leaseTone.color }}
              >
                <span>•</span>
                {leaseTone.label}
              </div>
              {pendingRequests.length ? (
                <div className="status-pill bg-[rgba(0,104,255,0.08)] text-[var(--accent-strong)]">
                  Pending:
                  <span className="font-mono text-[0.78rem] text-foreground">
                    {pendingRequests.length}
                  </span>
                </div>
              ) : null}
              {snapshot.last_intervention ? (
                <div className="status-pill bg-white text-muted">
                  Last command:
                  <span className="font-mono text-[0.78rem] text-foreground">
                    {snapshot.last_intervention}
                  </span>
                </div>
              ) : null}
            </div>

            <div>
              <h1 className="text-3xl font-black sm:text-4xl">{progressLabel}</h1>
              <p className="mt-2 max-w-3xl text-base leading-7 text-muted">
                {snapshot.current_step_label || "The runner will update this as it moves."}
              </p>
            </div>

            <div className="flex flex-wrap gap-2 text-sm">
              <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                Planner: <span className="font-medium text-foreground">{plannerLabel}</span>
              </div>
              <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                Mode: <span className="font-medium text-foreground">{executionModeLabel}</span>
              </div>
              <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                Recovery attempts:{" "}
                <span className="font-medium text-foreground">{snapshot.recovery_attempts}</span>
              </div>
              {telemetry.recovery_count ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Auto recoveries:{" "}
                  <span className="font-medium text-foreground">{telemetry.recovery_count}</span>
                </div>
              ) : null}
              <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                Goal phase: <span className="font-medium text-foreground">{snapshot.goal_phase}</span>
              </div>
              {phaseSummary ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Phases: <span className="font-medium text-foreground">{phaseSummary}</span>
                </div>
              ) : null}
              {avgDecisionLatency ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Avg decision: <span className="font-medium text-foreground">{avgDecisionLatency}</span>
                </div>
              ) : null}
              <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                Control seq: <span className="font-medium text-foreground">{snapshot.sequence_number}</span>
              </div>
              {leaseLabel ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Lease: <span className="font-medium text-foreground">{leaseLabel}</span>
                </div>
              ) : null}
              {remainingBudget ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Budget: <span className="font-medium text-foreground">{remainingBudget}</span>
                </div>
              ) : null}
              {activePhaseBudget ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Phase budget: <span className="font-medium text-foreground">{activePhaseBudget}</span>
                </div>
              ) : null}
              {recoveryReserve ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Recovery reserve: <span className="font-medium text-foreground">{recoveryReserve}</span>
                </div>
              ) : null}
              {telemetry.last_selector_strategy ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Last selector:{" "}
                  <span className="font-medium text-foreground">{telemetry.last_selector_strategy}</span>
                </div>
              ) : null}
              {telemetry.last_fallback_depth !== null && telemetry.last_fallback_depth > 0 ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Fallback depth:{" "}
                  <span className="font-medium text-foreground">{telemetry.last_fallback_depth}</span>
                </div>
              ) : null}
              {telemetry.last_selected_result ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Selected result:{" "}
                  <span className="font-medium text-foreground">{telemetry.last_selected_result}</span>
                </div>
              ) : null}
              {telemetry.last_recovery_strategy ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Last recovery:{" "}
                  <span className="font-medium text-foreground">
                    {telemetry.last_recovery_playbook
                      ? `${telemetry.last_recovery_playbook} / ${telemetry.last_recovery_strategy}`
                      : telemetry.last_recovery_strategy}
                  </span>
                </div>
              ) : null}
              {telemetry.stop_condition_checks ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Stop checks:{" "}
                  <span className="font-medium text-foreground">
                    {telemetry.stop_condition_matches}/{telemetry.stop_condition_checks}
                  </span>
                </div>
              ) : null}
              {telemetry.duplicate_request_count ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Replayed commands:{" "}
                  <span className="font-medium text-foreground">{telemetry.duplicate_request_count}</span>
                </div>
              ) : null}
              {telemetry.stale_intervention_rejections ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Stale rejects:{" "}
                  <span className="font-medium text-foreground">
                    {telemetry.stale_intervention_rejections}
                  </span>
                </div>
              ) : null}
              {telemetry.last_failure_category ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Last failure:{" "}
                  <span className="font-medium text-foreground">{telemetry.last_failure_category}</span>
                </div>
              ) : null}
              {snapshot.stream_age_seconds !== null ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Frame age:{" "}
                  <span className="font-medium text-foreground">{snapshot.stream_age_seconds.toFixed(1)}s</span>
                </div>
              ) : null}
              {snapshot.stop_condition ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Stop when:{" "}
                  <span className="font-medium text-foreground">{snapshot.stop_condition}</span>
                </div>
              ) : null}
              {decisionBudgetLabel ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Decision budget:{" "}
                  <span className="font-medium text-foreground">{decisionBudgetLabel}</span>
                </div>
              ) : null}
              {browserAgentDecisionCount ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Decisions so far:{" "}
                  <span className="font-medium text-foreground">{browserAgentDecisionCount}</span>
                </div>
              ) : null}
              {snapshot.session_expires_at ? (
                <div className="rounded-full border border-black/6 bg-white px-3 py-2 text-muted">
                  Session hold:{" "}
                  <span className="font-medium text-foreground">until about {snapshot.session_expires_at}</span>
                </div>
              ) : null}
            </div>

            {snapshot.last_agent_error ? (
              <div className="rounded-[1.15rem] border border-[rgba(181,60,41,0.16)] bg-[rgba(181,60,41,0.06)] px-4 py-3 text-sm leading-6 text-[var(--danger)]">
                Latest recovery blocker: {snapshot.last_agent_error}
              </div>
            ) : null}
            {leaseState === "stale" ? (
              <div className="rounded-[1.15rem] border border-[rgba(181,60,41,0.16)] bg-[rgba(181,60,41,0.06)] px-4 py-3 text-sm leading-6 text-[var(--danger)]">
                The live control lease is stale. Resync the socket before sending another intervention so commands do
                not target an older browser epoch.
              </div>
            ) : null}
            {operatorStateActive ? (
              <div className="rounded-[1.15rem] border border-[rgba(184,108,17,0.18)] bg-[rgba(184,108,17,0.08)] px-4 py-3 text-sm leading-6 text-[var(--warning)]">
                <strong className="font-semibold text-foreground">Human handoff active.</strong>{" "}
                {snapshot.operator_handoff_reason ??
                  "The agent paused because the current page needs a real person."}{" "}
                {snapshot.operator_handoff_source ? `Source: ${snapshot.operator_handoff_source}. ` : ""}
                {snapshot.operator_note ? `Latest note: ${snapshot.operator_note}. ` : ""}
                Use <span className="font-medium text-foreground">Take control</span> while you work in the live
                browser, then <span className="font-medium text-foreground">Return to agent</span> to resume from the
                current page state.
              </div>
            ) : null}
          </div>

          <div className="panel-soft px-4 py-4 sm:px-5">
            <p className="eyebrow">Mission</p>
            <p className="mt-2 break-all text-lg font-bold text-foreground">{snapshot.site_url}</p>
            <p className="mt-3 text-sm leading-6 text-muted">{snapshot.goal}</p>

            <div className="mt-5 flex flex-wrap gap-3">
              <button
                className="primary-button px-4 py-3 text-sm disabled:cursor-not-allowed disabled:opacity-55"
                disabled={isRerunning}
                onClick={() => void handleRerun()}
                type="button"
              >
                {isRerunning ? "Starting..." : rerunLabel}
              </button>
              <Link className="secondary-button px-4 py-3 text-sm" href="/new-test">
                New mission
              </Link>
            </div>

            {isBrowserAgent ? (
              <div className="mt-4 grid gap-2">
                <label className="grid gap-2">
                  <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                    Decision budget for next run
                  </span>
                  <input
                    className="input-shell px-4 py-3 text-base"
                    max={MAX_MAX_AGENT_STEPS}
                    min={MIN_MAX_AGENT_STEPS}
                    onChange={(event) => {
                      setRerunBudgetTouched(true);
                      setRerunBudgetSteps(clampMaxAgentSteps(Number(event.target.value)));
                    }}
                    type="number"
                    value={rerunBudgetSteps}
                  />
                </label>
                <p className="text-sm leading-6 text-muted">
                  The next browser-agent rerun will stop after {rerunBudgetSteps} decision
                  {rerunBudgetSteps === 1 ? "" : "s"} unless the goal finishes sooner.
                </p>
              </div>
            ) : null}

            <p className="mt-3 text-sm leading-6 text-muted">
              {launchFeedback ??
                (isBrowserAgent
                  ? "Rerun uses this mission, saved local settings from this browser, any retained login hint, and the decision budget shown above."
                  : "Rerun uses this mission, saved local settings from this browser, and any retained login hint.")}
            </p>
          </div>
        </div>
      </section>

      {usesHeuristicPlanner ? (
        <section className="mb-5 rounded-[1.35rem] border border-[rgba(184,108,17,0.2)] bg-[rgba(184,108,17,0.08)] px-4 py-3 text-sm leading-6 text-[var(--warning)]">
          This run is using the heuristic planner, not a real model-backed planner. Generic flows may work, but
          OAuth or site-specific login paths usually need an LLM planner plus clearer site actions.
        </section>
      ) : null}

      {isGoalCompletedLive ? (
        <section className="mb-5 rounded-[1.35rem] border border-[rgba(13,138,96,0.18)] bg-[rgba(13,138,96,0.08)] px-4 py-3 text-sm leading-6 text-[var(--success)]">
          Goal {snapshot.goal_phase} is complete, but the browser session is still live. You can keep sending manual
          commands, continue with a new goal, or end the session explicitly when you are done.
        </section>
      ) : null}

      <section className="mb-5">
        <InterventionInput
          key={`${snapshot.goal_phase}:${snapshot.status}:${snapshot.session_state}`}
          compact
          disabled={connectionState === "offline"}
          heading="Live Controls"
          isSending={pendingRequests.length > 0}
          lastFeedback={feedbackText}
          runStatus={snapshot.status}
          sessionState={snapshot.session_state}
          onSend={sendCommand}
        />
      </section>

      <section className="grid gap-5 lg:h-[clamp(44rem,68vh,56rem)] lg:min-h-[44rem] lg:grid-cols-[minmax(0,1.7fr)_minmax(24rem,0.95fr)] lg:overflow-hidden 2xl:h-[clamp(48rem,72vh,60rem)] 2xl:grid-cols-[minmax(0,1.95fr)_minmax(26rem,0.88fr)]">
        <div className="min-w-0 lg:min-h-0">
          <BrowserViewer
            currentStepLabel={snapshot.current_step_label}
            latestFrameAt={snapshot.latest_frame_at}
            runId={runId}
            statusLabel={`${snapshot.status} / ${connectionTone.label}`}
            streamAgeSeconds={snapshot.stream_age_seconds}
            streamIssue={snapshot.stream_issue}
            streamStatus={snapshot.stream_status}
          />
        </div>

        <div className="grid min-w-0 gap-5 lg:min-h-0 lg:grid-rows-[minmax(0,0.82fr)_minmax(0,1.18fr)] lg:overflow-hidden">
          <InterventionHistoryPanel items={snapshot.recent_interventions} pendingItems={pendingRequests} />
          <AgentLog items={snapshot.logs} />
        </div>
      </section>
    </main>
  );
}
