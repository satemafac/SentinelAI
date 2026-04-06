"use client";

import { startTransition, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { formatApiError, getApiBase } from "@/lib/runtime";

export default function DemoPage() {
  const router = useRouter();
  const apiBase = useMemo(() => getApiBase(), []);
  const [isStarting, setIsStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [apiStatus, setApiStatus] = useState<"checking" | "ready" | "offline">("checking");

  useEffect(() => {
    let cancelled = false;

    async function checkApi() {
      try {
        const response = await fetch(`${apiBase}/api/health`, {
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error(
            `The backend health check returned ${response.status}. Check NEXT_PUBLIC_API_BASE_URL or your reverse proxy.`,
          );
        }
        if (!cancelled) {
          setApiStatus("ready");
          setError(null);
        }
      } catch (healthError) {
        if (!cancelled) {
          setApiStatus("offline");
          setError(
            formatApiError(
              healthError,
              "The live demo cannot start yet.",
              apiBase,
            ),
          );
        }
      }
    }

    void checkApi();
    return () => {
      cancelled = true;
    };
  }, [apiBase]);

  async function startDemo() {
    setIsStarting(true);
    setError(null);

    try {
      const response = await fetch(`${apiBase}/api/demo/start`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          site_url: "https://example.com",
          goal: "Open the homepage, inspect the links, and prove the live browser console works.",
          stop_condition: "Stop after the first exploration step is complete.",
        }),
      });

      if (!response.ok) {
        throw new Error(
          response.status === 404
            ? `The live demo API is not available at ${apiBase || "the current site origin"}. Check NEXT_PUBLIC_API_BASE_URL or your reverse proxy.`
            : "The live demo could not be started.",
        );
      }

      const payload = (await response.json()) as { run_id: string };
      startTransition(() => {
        router.push(`/run/${payload.run_id}`);
      });
    } catch (demoError) {
      setError(formatApiError(demoError, "The live demo could not be started.", apiBase));
      setApiStatus("offline");
      setIsStarting(false);
    }
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-5xl flex-col px-5 py-6 sm:px-8 lg:px-10">
      <section className="panel relative overflow-hidden px-6 py-8 sm:px-10 sm:py-12">
        <div className="absolute inset-0 bg-[radial-gradient(circle_at_top_left,rgba(0,104,255,0.18),transparent_24%),radial-gradient(circle_at_bottom_right,rgba(122,196,116,0.16),transparent_24%)]" />
        <div className="relative mx-auto flex max-w-3xl flex-col gap-7 text-center">
          <div className="space-y-4">
            <p className="eyebrow">One-Click Demo</p>
            <h1 className="text-4xl font-black text-balance sm:text-5xl">
              Start the live console without filling a form first.
            </h1>
            <p className="text-lg leading-8 text-muted">
              This launches a fixed example.com run so the browser stream,
              activity log, and intervention loop are visible immediately.
            </p>
          </div>

          <div className="panel-soft grid gap-3 px-5 py-5 text-left text-sm leading-7 text-muted">
            <p>
              <strong className="text-foreground">Target site:</strong>{" "}
              https://example.com
            </p>
            <p>
              <strong className="text-foreground">Goal:</strong> prove the live
              browser, logs, and command loop work end-to-end.
            </p>
            <p>
              <strong className="text-foreground">Good for:</strong> validation,
              demos, and UI iteration while deeper planner work is still landing.
            </p>
            <p>
              <strong className="text-foreground">Fastest commands:</strong>{" "}
              pause, resume, scroll, open first link, stop.
            </p>
          </div>

          <div
            className={`rounded-2xl border px-4 py-3 text-sm font-medium ${
              apiStatus === "ready"
                ? "border-[rgba(13,138,96,0.16)] bg-[rgba(13,138,96,0.08)] text-[var(--success)]"
                : apiStatus === "checking"
                  ? "border-black/8 bg-black/[0.03] text-muted"
                  : "border-[rgba(181,60,41,0.18)] bg-[rgba(181,60,41,0.08)] text-[var(--danger)]"
            }`}
          >
            {apiStatus === "ready"
              ? `Backend ready at ${apiBase || "the current site origin"}.`
              : apiStatus === "checking"
                ? "Checking backend connection..."
                : `Backend not reachable at ${apiBase || "the current site origin"}.`}
          </div>

          {error ? (
            <div className="rounded-2xl border border-[rgba(181,60,41,0.18)] bg-[rgba(181,60,41,0.08)] px-4 py-3 text-sm font-medium text-[var(--danger)]">
              {error}
            </div>
          ) : null}

          <div className="flex flex-col gap-3 sm:flex-row sm:justify-center">
            <button
              className="primary-button text-lg disabled:cursor-not-allowed disabled:opacity-55"
              disabled={isStarting}
              onClick={() => void startDemo()}
              type="button"
            >
              {isStarting ? "Starting Demo..." : "Launch Live Demo"}
            </button>
            <button
              className="secondary-button text-lg"
              onClick={() => router.push("/new-test")}
              type="button"
            >
              Build a Custom Mission
            </button>
          </div>
        </div>
      </section>
    </main>
  );
}
