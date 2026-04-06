"use client";

import Link from "next/link";
import { startTransition, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { formatApiError, getApiBase } from "@/lib/runtime";
import type { MissionRunResponse, MissionSummary } from "@/lib/types";

const STATUS_STYLES: Record<string, { bg: string; color: string; label: string }> = {
  queued: { bg: "rgba(0,104,255,0.12)", color: "var(--accent-strong)", label: "Queued" },
  running: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Running" },
  paused: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", label: "Paused" },
  stopped: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Stopped" },
  completed: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Completed" },
  failed: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", label: "Failed" },
  saved: { bg: "rgba(24,36,61,0.08)", color: "var(--ink)", label: "Saved" },
};

function formatTimestamp(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "Just now";
  }

  return date.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function hostLabel(siteUrl: string) {
  try {
    return new URL(siteUrl).host;
  } catch {
    return siteUrl;
  }
}

export function DashboardShell() {
  const router = useRouter();
  const apiBase = useMemo(() => getApiBase(), []);
  const [missions, setMissions] = useState<MissionSummary[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [launchingMissionId, setLaunchingMissionId] = useState<string | null>(null);

  useEffect(() => {
    async function loadMissions() {
      try {
        setError(null);
        const response = await fetch(`${apiBase}/api/missions?limit=6`, {
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error("Recent missions could not be loaded.");
        }

        const payload = (await response.json()) as MissionSummary[];
        setMissions(payload);
      } catch (loadError) {
        setError(formatApiError(loadError, "Recent missions could not be loaded.", apiBase));
      } finally {
        setIsLoading(false);
      }
    }

    void loadMissions();
  }, [apiBase]);

  async function launchMission(missionId: string) {
    setLaunchingMissionId(missionId);
    setError(null);

    try {
      const response = await fetch(`${apiBase}/api/missions/${missionId}/runs`, {
        method: "POST",
      });
      if (!response.ok) {
        throw new Error("The mission could not be launched.");
      }

      const payload = (await response.json()) as MissionRunResponse;
      startTransition(() => {
        router.push(`/run/${payload.run_id}`);
      });
    } catch (launchError) {
      setError(formatApiError(launchError, "The mission could not be launched.", apiBase));
      setLaunchingMissionId(null);
    }
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-7xl flex-col px-5 py-6 sm:px-8 lg:px-10">
      <section className="panel relative overflow-hidden px-6 py-8 sm:px-10 sm:py-12">
        <div className="absolute inset-0 bg-[radial-gradient(circle_at_top_right,rgba(0,104,255,0.16),transparent_25%),radial-gradient(circle_at_bottom_left,rgba(122,196,116,0.14),transparent_28%)]" />
        <div className="relative grid gap-10 lg:grid-cols-[1.3fr_0.7fr] lg:items-end">
          <div className="space-y-6">
            <p className="eyebrow">Discovery-First QA</p>
            <div className="max-w-3xl space-y-4">
              <h1 className="text-4xl leading-tight font-black text-balance sm:text-6xl">
                Start one mission. Keep every next move obvious.
              </h1>
              <p className="max-w-2xl text-lg leading-8 text-muted sm:text-xl">
                The dashboard now reads from saved missions, not placeholders. Start a test,
                reopen the latest run, or launch a saved mission again without digging.
              </p>
            </div>
            <div className="flex flex-col gap-3 sm:flex-row">
              <Link className="primary-button text-lg" href="/new-test">
                Start a Test
              </Link>
              <Link className="secondary-button text-lg" href="/demo">
                Open the Live Demo
              </Link>
            </div>
          </div>

          <div className="panel-soft grid gap-4 p-5 sm:p-6">
            <div className="grid gap-2">
              <p className="eyebrow">How It Works</p>
              <p className="text-lg font-bold">The mental model stays simple.</p>
            </div>
            <ol className="grid gap-3 text-sm leading-6 text-muted sm:text-base">
              <li className="rounded-2xl bg-white/75 px-4 py-4">
                <strong className="mr-2 text-foreground">1.</strong>
                Save a mission with a URL and goal.
              </li>
              <li className="rounded-2xl bg-white/75 px-4 py-4">
                <strong className="mr-2 text-foreground">2.</strong>
                The live run opens immediately from that mission.
              </li>
              <li className="rounded-2xl bg-white/75 px-4 py-4">
                <strong className="mr-2 text-foreground">3.</strong>
                Reopen the latest run from here when you need context fast.
              </li>
            </ol>
          </div>
        </div>
      </section>

      <section className="mt-8 space-y-5">
        <div className="flex items-center justify-between gap-4">
          <div>
            <p className="eyebrow">Recent Missions</p>
            <h2 className="mt-2 text-2xl font-black sm:text-3xl">
              Pick up where you left off
            </h2>
          </div>
          <Link className="secondary-button text-sm sm:text-base" href="/new-test">
            New Mission
          </Link>
        </div>

        {error ? (
          <div className="rounded-2xl border border-[rgba(181,60,41,0.18)] bg-[rgba(181,60,41,0.08)] px-4 py-3 text-sm font-medium text-[var(--danger)]">
            {error}
          </div>
        ) : null}

        {isLoading ? (
          <div className="grid gap-4 lg:grid-cols-3">
            {[0, 1, 2].map((index) => (
              <div key={index} className="panel flex min-h-[18rem] animate-pulse flex-col gap-5 p-5">
                <div className="h-6 w-28 rounded-full bg-black/6" />
                <div className="space-y-3">
                  <div className="h-5 w-3/5 rounded-full bg-black/6" />
                  <div className="h-4 w-full rounded-full bg-black/6" />
                  <div className="h-4 w-4/5 rounded-full bg-black/6" />
                </div>
                <div className="mt-auto h-11 rounded-2xl bg-black/6" />
              </div>
            ))}
          </div>
        ) : missions.length === 0 ? (
          <div className="panel flex flex-col items-start gap-4 px-6 py-6">
            <div className="space-y-2">
              <p className="eyebrow">Nothing saved yet</p>
              <h3 className="text-2xl font-black">Start one mission to make this page useful.</h3>
              <p className="max-w-2xl text-sm leading-6 text-muted">
                The first mission becomes the anchor for runs, discovery, and later planning work.
              </p>
            </div>
            <Link className="primary-button" href="/new-test">
              Create the First Mission
            </Link>
          </div>
        ) : (
          <div className="grid gap-4 lg:grid-cols-3">
            {missions.map((mission) => {
              const tone = STATUS_STYLES[mission.latest_run_status ?? "saved"] ?? STATUS_STYLES.saved;
              const hasRun = Boolean(mission.latest_run_id);

              return (
                <article key={mission.id} className="panel flex flex-col gap-5 p-5">
                  <div className="flex items-start justify-between gap-4">
                    <div className="space-y-2">
                      <div
                        className="status-pill"
                        style={{
                          backgroundColor: tone.bg,
                          color: tone.color,
                        }}
                      >
                        <span>●</span>
                        {tone.label}
                      </div>
                      <p className="text-sm text-muted">{hostLabel(mission.site_url)}</p>
                    </div>
                    <p className="text-xs font-medium uppercase tracking-[0.18em] text-muted">
                      {formatTimestamp(mission.created_at)}
                    </p>
                  </div>

                  <div className="space-y-3">
                    <h3 className="text-xl font-bold text-balance">{mission.goal}</h3>
                    <p className="text-sm leading-6 text-muted">
                      {mission.stop_condition || "No explicit stop condition yet."}
                    </p>
                  </div>

                  <div className="grid gap-2 text-sm text-muted">
                    <p>
                      <strong className="text-foreground">Runs:</strong> {mission.run_count}
                    </p>
                    <p>
                      <strong className="text-foreground">Latest action:</strong>{" "}
                      {hasRun ? "Open the latest live console." : "Launch this mission for the first time."}
                    </p>
                  </div>

                  {hasRun ? (
                    <Link className="primary-button mt-auto text-center" href={`/run/${mission.latest_run_id}`}>
                      Open Latest Run
                    </Link>
                  ) : (
                    <button
                      className="primary-button mt-auto disabled:cursor-not-allowed disabled:opacity-55"
                      disabled={launchingMissionId === mission.id}
                      onClick={() => void launchMission(mission.id)}
                      type="button"
                    >
                      {launchingMissionId === mission.id ? "Launching..." : "Run Mission"}
                    </button>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </section>
    </main>
  );
}
