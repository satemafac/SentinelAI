"use client";

import { useState } from "react";
import type { InterventionRequest, SessionState } from "@/lib/types";

type InterventionInputProps = {
  disabled?: boolean;
  isSending?: boolean;
  lastFeedback?: string | null;
  runStatus?: string;
  sessionState?: SessionState;
  heading?: string;
  compact?: boolean;
  onSend: (request: InterventionRequest) => Promise<void> | void;
};

type StructuredAction =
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

type QuickAction = {
  label: string;
  request: InterventionRequest;
  tone?: "default" | "danger";
};

const QUICK_ACTIONS: QuickAction[] = [
  { label: "Take control", request: { type: "intervention", action: "operator_takeover" } },
  { label: "Return to agent", request: { type: "intervention", action: "return_to_agent" } },
  { label: "Pause", request: { type: "intervention", action: "pause" } },
  { label: "Resume", request: { type: "intervention", action: "resume" } },
  { label: "Scroll", request: { type: "intervention", action: "scroll" } },
  { label: "Open link", request: { type: "intervention", action: "open_first_link" } },
  { label: "Wait 2s", request: { type: "intervention", action: "wait", data: { duration_ms: 2000 } } },
  { label: "Screenshot", request: { type: "intervention", action: "screenshot" } },
  { label: "Stop run", request: { type: "intervention", action: "stop" }, tone: "danger" },
];

const ACTION_OPTIONS: Array<{ label: string; value: StructuredAction }> = [
  { label: "Continue with new goal", value: "continue_goal" },
  { label: "Take control", value: "operator_takeover" },
  { label: "Return to agent", value: "return_to_agent" },
  { label: "Operator note", value: "note" },
  { label: "Scroll page", value: "scroll" },
  { label: "Open URL", value: "open" },
  { label: "Open first link", value: "open_first_link" },
  { label: "Click target", value: "click" },
  { label: "Type text", value: "type" },
  { label: "Wait", value: "wait" },
  { label: "Recover", value: "recover" },
  { label: "Go home", value: "home" },
  { label: "Pause", value: "pause" },
  { label: "Resume", value: "resume" },
  { label: "Screenshot", value: "screenshot" },
  { label: "Stop run", value: "stop" },
];

const FINISHED_STATUSES = new Set(["completed", "failed", "stopped"]);

function getDefaultBuilderAction(runStatus?: string, sessionState?: SessionState): StructuredAction {
  return runStatus === "completed" && sessionState === "goal_completed" ? "continue_goal" : "scroll";
}

function buildStructuredRequest({
  action,
  goal,
  stopCondition,
  url,
  selector,
  text,
  x,
  y,
  amount,
  durationMs,
  note,
}: {
  action: StructuredAction;
  goal: string;
  stopCondition: string;
  url: string;
  selector: string;
  text: string;
  x: string;
  y: string;
  amount: string;
  durationMs: string;
  note: string;
}): { request: InterventionRequest | null; error: string | null } {
  if (
    action === "pause" ||
    action === "resume" ||
    action === "stop" ||
    action === "home" ||
    action === "screenshot"
  ) {
    return { request: { type: "intervention", action }, error: null };
  }

  if (action === "operator_takeover" || action === "return_to_agent") {
    return {
      request: {
        type: "intervention",
        action,
        data: note.trim() ? { note: note.trim() } : undefined,
      },
      error: null,
    };
  }

  if (action === "note") {
    if (!note.trim()) {
      return { request: null, error: "Operator note needs text." };
    }
    return {
      request: {
        type: "intervention",
        action: "note",
        data: { note: note.trim() },
      },
      error: null,
    };
  }

  if (action === "continue_goal") {
    if (!goal.trim()) {
      return { request: null, error: "Continue with new goal needs the next goal." };
    }
    return {
      request: {
        type: "intervention",
        action: "continue_goal",
        data: {
          goal: goal.trim(),
          stop_condition: stopCondition.trim() || undefined,
        },
      },
      error: null,
    };
  }

  if (action === "open_first_link") {
    return { request: { type: "intervention", action }, error: null };
  }

  if (action === "open") {
    if (!url.trim()) {
      return { request: null, error: "Open URL needs a destination." };
    }
    return {
      request: { type: "intervention", action: "open", data: { url: url.trim() } },
      error: null,
    };
  }

  if (action === "scroll") {
    return {
      request: {
        type: "intervention",
        action: "scroll",
        data: amount.trim() ? { amount: Number(amount) } : undefined,
      },
      error: amount.trim() && Number.isNaN(Number(amount)) ? "Scroll amount must be a number." : null,
    };
  }

  if (action === "click") {
    if (selector.trim()) {
      return {
        request: { type: "intervention", action: "click", data: { selector: selector.trim() } },
        error: null,
      };
    }
    if (!x.trim() || !y.trim()) {
      return { request: null, error: "Click needs a selector or both X and Y coordinates." };
    }
    if (Number.isNaN(Number(x)) || Number.isNaN(Number(y))) {
      return { request: null, error: "Click coordinates must be numbers." };
    }
    return {
      request: {
        type: "intervention",
        action: "click",
        data: { x: Number(x), y: Number(y) },
      },
      error: null,
    };
  }

  if (action === "type") {
    if (!selector.trim() || !text.trim()) {
      return { request: null, error: "Type needs both a selector and text." };
    }
    return {
      request: {
        type: "intervention",
        action: "type",
        data: { selector: selector.trim(), text: text.trim() },
      },
      error: null,
    };
  }

  if (action === "wait") {
    if (!durationMs.trim() || Number.isNaN(Number(durationMs))) {
      return { request: null, error: "Wait needs a duration in milliseconds." };
    }
    return {
      request: {
        type: "intervention",
        action: "wait",
        data: { duration_ms: Number(durationMs) },
      },
      error: null,
    };
  }

  if (action === "recover") {
    return {
      request: {
        type: "intervention",
        action: "recover",
        data: { strategy: "retry_last_action" },
      },
      error: null,
    };
  }

  return { request: null, error: "That action is not available yet." };
}

export function InterventionInput({
  disabled,
  isSending,
  lastFeedback,
  runStatus,
  sessionState,
  heading = "Steer the Agent",
  compact = false,
  onSend,
}: InterventionInputProps) {
  const [rawCommand, setRawCommand] = useState("");
  const [builderAction, setBuilderAction] = useState<StructuredAction>(() => getDefaultBuilderAction(runStatus, sessionState));
  const [goal, setGoal] = useState("");
  const [stopCondition, setStopCondition] = useState("");
  const [url, setUrl] = useState("");
  const [selector, setSelector] = useState("");
  const [text, setText] = useState("");
  const [x, setX] = useState("");
  const [y, setY] = useState("");
  const [amount, setAmount] = useState("");
  const [durationMs, setDurationMs] = useState("1200");
  const [note, setNote] = useState("");
  const [builderFeedback, setBuilderFeedback] = useState<string | null>(null);

  const isGoalCompleted = runStatus === "completed" && sessionState === "goal_completed";
  const isEnded =
    sessionState === "ended" || (sessionState === undefined && runStatus ? FINISHED_STATUSES.has(runStatus) : false);
  const isLocked = Boolean(disabled || isEnded);

  async function submitRaw(nextCommand?: string) {
    const value = (nextCommand ?? rawCommand).trim();
    if (!value || isLocked) {
      return;
    }

    await onSend({ type: "intervention", command: value });
    setRawCommand("");
  }

  async function submitBuilder() {
    if (isLocked) {
      return;
    }

    const { request, error } = buildStructuredRequest({
      action: builderAction,
      goal,
      stopCondition,
      url,
      selector,
      text,
      x,
      y,
      amount,
      durationMs,
      note,
    });

    if (!request || error) {
      setBuilderFeedback(error ?? "The command builder is incomplete.");
      return;
    }

    setBuilderFeedback(null);
    await onSend(request);
  }

  function renderBuilderFields() {
    if (builderAction === "continue_goal") {
      return (
        <div className="grid gap-3">
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setGoal(event.target.value)}
            placeholder="Describe the next goal for this same browser session"
            value={goal}
          />
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setStopCondition(event.target.value)}
            placeholder="Optional stop condition for the follow-up goal"
            value={stopCondition}
          />
        </div>
      );
    }

    if (builderAction === "operator_takeover" || builderAction === "return_to_agent" || builderAction === "note") {
      return (
        <textarea
          className="input-shell min-h-[7.5rem] px-4 py-3 text-sm"
          disabled={isLocked}
          onChange={(event) => setNote(event.target.value)}
          placeholder={
            builderAction === "operator_takeover"
              ? "Optional note for why the human is taking over"
              : builderAction === "return_to_agent"
                ? "Optional note about what the human already handled"
                : "Describe what the operator observed or changed"
          }
          value={note}
        />
      );
    }

    if (builderAction === "open") {
      return (
        <input
          className="input-shell px-4 py-3 text-sm"
          disabled={isLocked}
          onChange={(event) => setUrl(event.target.value)}
          placeholder="https://example.com/dashboard"
          value={url}
        />
      );
    }

    if (builderAction === "scroll") {
      return (
        <input
          className="input-shell px-4 py-3 text-sm"
          disabled={isLocked}
          onChange={(event) => setAmount(event.target.value)}
          placeholder="Optional pixels, for example 900"
          value={amount}
        />
      );
    }

    if (builderAction === "click") {
      return (
        <div className="grid gap-3 md:grid-cols-[minmax(0,1.2fr)_repeat(2,minmax(0,0.6fr))]">
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setSelector(event.target.value)}
            placeholder="Selector, for example #submit"
            value={selector}
          />
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setX(event.target.value)}
            placeholder="X"
            value={x}
          />
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setY(event.target.value)}
            placeholder="Y"
            value={y}
          />
        </div>
      );
    }

    if (builderAction === "type") {
      return (
        <div className="grid gap-3">
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setSelector(event.target.value)}
            placeholder="Selector, for example input[name=email]"
            value={selector}
          />
          <input
            className="input-shell px-4 py-3 text-sm"
            disabled={isLocked}
            onChange={(event) => setText(event.target.value)}
            placeholder="Text to type"
            value={text}
          />
        </div>
      );
    }

    if (builderAction === "wait") {
      return (
        <input
          className="input-shell px-4 py-3 text-sm"
          disabled={isLocked}
          onChange={(event) => setDurationMs(event.target.value)}
          placeholder="1200"
          value={durationMs}
        />
      );
    }

    if (builderAction === "recover") {
      return (
        <div className="rounded-[1rem] border border-black/6 bg-white px-4 py-3 text-sm text-muted">
          Retry the browser-agent from the current page state using `retry_last_action`.
        </div>
      );
    }

    return (
      <div className="rounded-[1rem] border border-black/6 bg-white px-4 py-3 text-sm text-muted">
        No additional fields are required for this action.
      </div>
    );
  }

  return (
    <section className={`panel ${compact ? "px-4 py-4 sm:px-5" : "flex h-full min-h-[28rem] flex-col px-4 py-4 sm:px-5"}`}>
      <div className="space-y-2">
        <p className="eyebrow">{heading}</p>
        <p className="text-sm leading-6 text-muted">
          Use a quick action first. The builder sends structured commands; the raw box stays available for edge cases.
        </p>
        {isGoalCompleted ? (
          <div className="flex flex-wrap items-center gap-3">
            <p className="text-sm leading-6 text-[var(--success)]">
              The initial goal is complete. You can keep steering this session, send a follow-up goal, or end it when you are finished.
            </p>
            <button
              className="secondary-button px-3 py-2 text-sm"
              disabled={isLocked}
              onClick={() => {
                setBuilderAction("continue_goal");
                setBuilderFeedback(null);
              }}
              type="button"
            >
              Continue with new goal
            </button>
          </div>
        ) : null}
      </div>

      <div className="mt-4 flex flex-wrap gap-2">
        {QUICK_ACTIONS.map((action) => (
          <button
            key={action.label}
            className={`secondary-button px-3 py-2 text-sm ${action.tone === "danger" ? "border-[rgba(181,60,41,0.18)] text-[var(--danger)]" : ""}`}
            disabled={isLocked}
            onClick={() => {
              void onSend(action.request);
            }}
            type="button"
          >
            {action.label}
          </button>
        ))}
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)]">
        <div className="rounded-[1.15rem] border border-black/5 bg-[var(--surface-muted)] px-4 py-4">
          <div className="flex items-center justify-between gap-3">
            <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
              Guided command
            </span>
            <span className="text-xs font-medium uppercase tracking-[0.12em] text-muted">
              structured socket payload
            </span>
          </div>

          <div className="mt-4 grid gap-3">
            <select
              className="input-shell px-4 py-3 text-sm"
              disabled={isLocked}
              onChange={(event) => setBuilderAction(event.target.value as StructuredAction)}
              value={builderAction}
            >
              {ACTION_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>

            {renderBuilderFields()}

            <button
              className="primary-button px-4 py-3 text-sm disabled:cursor-not-allowed disabled:opacity-55"
              disabled={isLocked}
              onClick={() => void submitBuilder()}
              type="button"
            >
              {isSending ? "Command pending..." : "Send guided command"}
            </button>
          </div>

          <p className="mt-3 min-h-6 text-sm text-muted">
            {builderFeedback ??
              "Examples: click by selector, open a URL, wait 1200ms, or reset recovery without writing raw syntax."}
          </p>
        </div>

        <div className="rounded-[1.15rem] border border-black/5 bg-[var(--surface-muted)] px-4 py-4">
          <div className="flex items-center justify-between gap-3">
            <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
              Raw command
            </span>
            <span className="text-xs font-medium uppercase tracking-[0.12em] text-muted">
              legacy fallback
            </span>
          </div>

          <div className="mt-4 grid gap-3">
            {compact ? (
              <input
                className="input-shell px-4 py-3 text-base"
                disabled={isLocked}
                onChange={(event) => setRawCommand(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    void submitRaw();
                  }
                }}
                placeholder='Try "scroll", "click 200 200", or "type input[name=email] :: demo@example.com".'
                value={rawCommand}
              />
            ) : (
              <textarea
                className="input-shell min-h-40 resize-y px-4 py-4 text-base leading-7"
                disabled={isLocked}
                onChange={(event) => setRawCommand(event.target.value)}
                onKeyDown={(event) => {
                  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                    event.preventDefault();
                    void submitRaw();
                  }
                }}
                placeholder='Try "scroll", "click 200 200", or "type input[name=email] :: demo@example.com".'
                value={rawCommand}
              />
            )}

            <button
              className="secondary-button px-4 py-3 text-sm disabled:cursor-not-allowed disabled:opacity-55"
              disabled={isLocked || !rawCommand.trim()}
              onClick={() => void submitRaw()}
              type="button"
            >
              Send raw command
            </button>
          </div>

          <div className="mt-4 flex flex-wrap gap-2 text-sm text-muted">
            {[
              "operator takeover",
              "return to agent",
              "note :: solved captcha manually",
              "scroll 900",
              "open first link",
              "type selector :: text",
            ].map(
              (example) => (
                <span
                  key={example}
                  className="rounded-full border border-black/6 bg-white px-3 py-1 font-mono text-[0.78rem] text-foreground"
                >
                  {example}
                </span>
              ),
            )}
          </div>
        </div>
      </div>

      <p className="mt-4 min-h-6 text-sm text-muted">
        {lastFeedback ??
          (isEnded
            ? "This session is finished. Start another one to send more commands."
            : isGoalCompleted
              ? "The initial goal is done. Keep steering or send a follow-up goal on the live socket."
            : "Commands are sent instantly over the live socket.")}
      </p>
    </section>
  );
}
