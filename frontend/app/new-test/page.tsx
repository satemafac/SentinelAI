"use client";

import { startTransition, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  clearSavedAgentConfig,
  loadSavedAgentConfig,
  saveAgentConfig,
} from "@/lib/agent-config";
import {
  clampMaxAgentSteps,
  DEFAULT_MAX_AGENT_STEPS,
  MAX_MAX_AGENT_STEPS,
  MIN_MAX_AGENT_STEPS,
} from "@/lib/agent-settings";
import { formatApiError, getApiBase } from "@/lib/runtime";
import type { MissionRunResponse, MissionSummary } from "@/lib/types";

const EXAMPLE_URL = "https://example.com";
const EXAMPLE_GOAL = "Test the signup path and stop when billing is visible.";
const MIN_GOAL_LENGTH = 8;

function normalizeUrl(value: string) {
  const trimmed = value.trim();
  if (!trimmed) {
    return "";
  }

  return /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
}

export default function NewTestPage() {
  const router = useRouter();
  const apiBase = useMemo(() => getApiBase(), []);
  const [siteUrl, setSiteUrl] = useState(EXAMPLE_URL);
  const [goal, setGoal] = useState(EXAMPLE_GOAL);
  const [stopCondition, setStopCondition] = useState("Stop when billing is visible.");
  const [credentials, setCredentials] = useState("");
  const [plannerProvider, setPlannerProvider] = useState<"heuristic" | "openai" | "anthropic">(
    "heuristic",
  );
  const [plannerModel, setPlannerModel] = useState("");
  const [plannerApiKey, setPlannerApiKey] = useState("");
  const [customMaxAgentSteps, setCustomMaxAgentSteps] = useState(false);
  const [maxAgentSteps, setMaxAgentSteps] = useState(DEFAULT_MAX_AGENT_STEPS);
  const [hasLoadedSavedAgentConfig, setHasLoadedSavedAgentConfig] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  useEffect(() => {
    const saved = loadSavedAgentConfig();
    if (saved) {
      setPlannerProvider(saved.plannerProvider);
      setPlannerModel(saved.plannerModel);
      setPlannerApiKey(saved.plannerApiKey);
      setCredentials(saved.credentialsHint);
      setCustomMaxAgentSteps(saved.customMaxAgentSteps);
      setMaxAgentSteps(saved.maxAgentSteps);
    }
    setHasLoadedSavedAgentConfig(true);
  }, []);

  useEffect(() => {
    if (!hasLoadedSavedAgentConfig) {
      return;
    }

    saveAgentConfig({
      plannerProvider,
      plannerModel,
      plannerApiKey,
      credentialsHint: credentials,
      customMaxAgentSteps,
      maxAgentSteps,
    });
  }, [
    customMaxAgentSteps,
    hasLoadedSavedAgentConfig,
    maxAgentSteps,
    plannerApiKey,
    plannerModel,
    plannerProvider,
    credentials,
  ]);

  const normalizedSiteUrl = useMemo(() => normalizeUrl(siteUrl), [siteUrl]);
  const goalLength = goal.trim().length;
  const hasValidUrl = Boolean(normalizedSiteUrl) && /^https?:\/\/.+/i.test(normalizedSiteUrl);
  const goalTooShort = goalLength < MIN_GOAL_LENGTH;
  const usingModelPlanner = plannerProvider !== "heuristic";
  const plannerConfigMissing =
    usingModelPlanner && (!plannerModel.trim() || !plannerApiKey.trim());
  const executionMode = usingModelPlanner ? "browser_agent" : "plan";
  const effectiveMaxAgentSteps = usingModelPlanner
    ? customMaxAgentSteps
      ? maxAgentSteps
      : DEFAULT_MAX_AGENT_STEPS
    : null;
  const isValid = hasValidUrl && !goalTooShort && !plannerConfigMissing;
  const hasStoredAgentSettings = Boolean(
    plannerModel.trim() ||
      plannerApiKey.trim() ||
      credentials.trim() ||
      usingModelPlanner ||
      customMaxAgentSteps,
  );
  const readinessHint = !hasValidUrl
    ? "Enter a valid website URL to unlock the run."
    : goalTooShort
      ? `Add ${MIN_GOAL_LENGTH - goalLength} more character${MIN_GOAL_LENGTH - goalLength === 1 ? "" : "s"} to the goal.`
      : usingModelPlanner && !plannerModel.trim()
        ? "Add a model name to unlock the general browser agent."
        : usingModelPlanner && !plannerApiKey.trim()
          ? "Paste an API key to unlock the general browser agent."
      : "Looks good. Start the run when you are ready.";

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!isValid) {
      setError(
        usingModelPlanner
          ? `Use a valid URL, a goal with at least ${MIN_GOAL_LENGTH} characters, and a model plus API key.`
          : `Use a valid URL and a goal with at least ${MIN_GOAL_LENGTH} characters.`,
      );
      return;
    }

    setError(null);
    setIsSubmitting(true);

    try {
      const missionResponse = await fetch(`${apiBase}/api/missions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          site_url: normalizedSiteUrl,
          goal: goal.trim(),
          stop_condition: stopCondition.trim(),
        }),
      });

      if (!missionResponse.ok) {
        const payload = (await missionResponse.json().catch(() => null)) as
          | { detail?: string }
          | null;
        throw new Error(payload?.detail ?? "The mission could not be saved.");
      }

      const mission = (await missionResponse.json()) as MissionSummary;
      const runResponse = await fetch(`${apiBase}/api/missions/${mission.id}/runs`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          credentials_hint: credentials.trim() || null,
          planner_provider: plannerProvider,
          planner_model: usingModelPlanner ? plannerModel.trim() : null,
          planner_api_key: usingModelPlanner ? plannerApiKey.trim() : null,
          execution_mode: executionMode,
          max_agent_steps: effectiveMaxAgentSteps,
        }),
      });
      if (!runResponse.ok) {
        const payload = (await runResponse.json().catch(() => null)) as
          | { detail?: string }
          | null;
        throw new Error(
          payload?.detail ?? "The mission was saved, but the live run could not be started.",
        );
      }

      const payload = (await runResponse.json()) as MissionRunResponse;
      startTransition(() => {
        router.push(`/run/${payload.run_id}`);
      });
    } catch (submissionError) {
      setError(formatApiError(submissionError, "The live run could not be started.", apiBase));
      setIsSubmitting(false);
    }
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-5xl flex-col px-5 py-6 sm:px-8 lg:px-10">
      <section className="panel relative overflow-hidden px-6 py-8 sm:px-10 sm:py-12">
        <div className="absolute inset-x-0 top-0 h-40 bg-[radial-gradient(circle_at_top,rgba(0,104,255,0.18),transparent_60%)]" />
        <div className="relative mx-auto flex max-w-3xl flex-col gap-8">
          <div className="space-y-4 text-center">
            <p className="eyebrow">New Mission</p>
            <h1 className="text-4xl leading-tight font-black text-balance sm:text-5xl">
              Start with the minimum the agent needs.
            </h1>
            <p className="text-lg leading-8 text-muted">
              URL, goal, and an optional stop condition. The agent should not
              need a settings page before it can move.
            </p>
          </div>

          <form className="grid gap-5" onSubmit={handleSubmit}>
            <label className="grid gap-2">
              <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                Website URL
              </span>
              <input
                autoFocus
                className="input-shell px-4 py-4 text-lg font-semibold"
                inputMode="url"
                name="site_url"
                placeholder="https://example.com"
                value={siteUrl}
                onChange={(event) => setSiteUrl(event.target.value)}
              />
            </label>

            <label className="grid gap-2">
              <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                What should the agent test?
              </span>
              <textarea
                className="input-shell min-h-38 resize-y px-4 py-4 text-lg leading-8"
                name="goal"
                placeholder="Describe the flow in plain English."
                value={goal}
                onChange={(event) => setGoal(event.target.value)}
              />
              <p className="text-sm leading-6 text-muted">
                Keep it short but specific. Example:{" "}
                <span className="font-medium text-foreground">Test login with valid account</span>.
              </p>
            </label>

            <label className="grid gap-2">
              <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                Stop when
              </span>
              <input
                className="input-shell px-4 py-4 text-base"
                name="stop_condition"
                placeholder="Optional. Example: billing is visible"
                value={stopCondition}
                onChange={(event) => setStopCondition(event.target.value)}
              />
            </label>

            <details className="panel-soft px-4 py-4">
              <summary className="cursor-pointer text-sm font-bold uppercase tracking-[0.18em] text-muted">
                Advanced: model-backed agent
              </summary>
              <div className="mt-4 grid gap-4">
                <p className="text-sm leading-6 text-muted">
                  Add your own provider, model, and API key to switch from the heuristic runner to
                  the general browser agent. These settings stay in this browser so reruns can reuse them.
                </p>

                <label className="grid gap-2">
                  <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                    Provider
                  </span>
                  <select
                    className="input-shell px-4 py-4 text-base"
                    value={plannerProvider}
                    onChange={(event) =>
                      setPlannerProvider(event.target.value as "heuristic" | "openai" | "anthropic")
                    }
                  >
                    <option value="heuristic">Heuristic only</option>
                    <option value="openai">OpenAI</option>
                    <option value="anthropic">Anthropic</option>
                  </select>
                </label>

                {usingModelPlanner ? (
                  <>
                    <label className="grid gap-2">
                      <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                        Model
                      </span>
                      <input
                        className="input-shell px-4 py-4 text-base"
                        placeholder="Enter the model name for your provider"
                        value={plannerModel}
                        onChange={(event) => setPlannerModel(event.target.value)}
                      />
                    </label>

                    <label className="grid gap-2">
                      <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                        API Key
                      </span>
                      <input
                        autoComplete="off"
                        className="input-shell px-4 py-4 text-base"
                        placeholder="Paste the provider API key for this run"
                        type="password"
                        value={plannerApiKey}
                        onChange={(event) => setPlannerApiKey(event.target.value)}
                      />
                    </label>

                    <p className="text-sm leading-6 text-muted">
                      Launch mode:{" "}
                      <span className="font-medium text-foreground">general browser agent</span>.
                    </p>

                    <div className="grid gap-3 rounded-[1rem] border border-black/6 bg-white/55 px-4 py-4">
                      <label className="flex items-start gap-3">
                        <input
                          checked={customMaxAgentSteps}
                          className="mt-1 h-4 w-4 rounded border-black/15"
                          onChange={(event) => setCustomMaxAgentSteps(event.target.checked)}
                          type="checkbox"
                        />
                        <span className="grid gap-1">
                          <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                            Custom decision budget
                          </span>
                          <span className="text-sm leading-6 text-muted">
                            Override the default browser-agent budget of {DEFAULT_MAX_AGENT_STEPS} decisions.
                            Allowed range: {MIN_MAX_AGENT_STEPS}-{MAX_MAX_AGENT_STEPS}.
                          </span>
                        </span>
                      </label>

                      {customMaxAgentSteps ? (
                        <label className="grid gap-2">
                          <span className="text-sm font-bold uppercase tracking-[0.18em] text-muted">
                            Decision budget
                          </span>
                          <input
                            className="input-shell px-4 py-4 text-base"
                            max={MAX_MAX_AGENT_STEPS}
                            min={MIN_MAX_AGENT_STEPS}
                            onChange={(event) => {
                              setMaxAgentSteps(clampMaxAgentSteps(Number(event.target.value)));
                            }}
                            type="number"
                            value={maxAgentSteps}
                          />
                        </label>
                      ) : (
                        <p className="text-sm leading-6 text-muted">
                          Decision budget:{" "}
                          <span className="font-medium text-foreground">
                            {DEFAULT_MAX_AGENT_STEPS} decisions
                          </span>
                          .
                        </p>
                      )}
                    </div>
                  </>
                ) : (
                  <p className="text-sm leading-6 text-muted">
                    Launch mode: <span className="font-medium text-foreground">deterministic runner</span>.
                  </p>
                )}

                <div className="flex flex-col gap-3 rounded-[1rem] border border-black/5 bg-white/55 px-4 py-3 text-sm leading-6 text-muted">
                  <p>
                    These settings and login hints are saved locally in this browser only so reruns do
                    not need to ask for them again.
                  </p>
                  <p>
                    Use <span className="font-medium text-foreground">Clear saved local settings</span> on shared
                    machines.
                  </p>
                  {hasStoredAgentSettings ? (
                    <button
                      className="secondary-button w-full sm:w-fit"
                      onClick={() => {
                        clearSavedAgentConfig();
                        setPlannerProvider("heuristic");
                        setPlannerModel("");
                        setPlannerApiKey("");
                        setCredentials("");
                        setCustomMaxAgentSteps(false);
                        setMaxAgentSteps(DEFAULT_MAX_AGENT_STEPS);
                      }}
                      type="button"
                    >
                      Clear saved local settings
                    </button>
                  ) : null}
                </div>
              </div>
            </details>

            <details className="panel-soft px-4 py-4">
              <summary className="cursor-pointer text-sm font-bold uppercase tracking-[0.18em] text-muted">
                Advanced: login hints
              </summary>
              <div className="mt-4 grid gap-2">
                <p className="text-sm leading-6 text-muted">
                  Keep this hidden until the run actually needs it. It is reused for reruns from this
                  browser and cleared with the saved local settings button above.
                </p>
                <textarea
                  className="input-shell min-h-24 resize-y px-4 py-3 text-base"
                  placeholder="Example: Use demo@example.com / password123"
                  value={credentials}
                  onChange={(event) => setCredentials(event.target.value)}
                />
              </div>
            </details>

            {error ? (
              <div className="rounded-2xl border border-[rgba(181,60,41,0.18)] bg-[rgba(181,60,41,0.08)] px-4 py-3 text-sm font-medium text-[var(--danger)]">
                {error}
              </div>
            ) : null}

            {!error ? (
              <p
                className={`text-sm leading-6 ${
                  isValid ? "text-[var(--success)]" : "text-muted"
                }`}
              >
                {readinessHint}
              </p>
            ) : null}

            <button
              className="primary-button w-full text-lg disabled:cursor-not-allowed disabled:opacity-55"
              disabled={!isValid || isSubmitting}
              type="submit"
            >
              {isSubmitting ? "Starting Live Test..." : "Start Test"}
            </button>

            <p className="text-center text-sm leading-6 text-muted">
              This flow saves the mission first, then launches the live run from
              that mission so the dashboard stays useful later.
            </p>
          </form>
        </div>
      </section>
    </main>
  );
}
