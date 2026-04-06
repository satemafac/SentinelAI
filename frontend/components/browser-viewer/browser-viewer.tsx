/* eslint-disable @next/next/no-img-element */

"use client";

import { useMemo, useState } from "react";
import { getApiBase } from "@/lib/runtime";
import type { StreamStatus } from "@/lib/types";

type BrowserViewerProps = {
  runId: string;
  currentStepLabel: string;
  statusLabel: string;
  streamStatus: StreamStatus;
  streamIssue: string | null;
  streamAgeSeconds: number | null;
  latestFrameAt: string | null;
};

const STREAM_STYLES: Record<StreamStatus, { bg: string; color: string; label: string }> = {
  idle: { bg: "rgba(24,36,61,0.1)", color: "var(--ink)", label: "Idle" },
  live: { bg: "rgba(13,138,96,0.12)", color: "var(--success)", label: "Live" },
  stale: { bg: "rgba(184,108,17,0.12)", color: "var(--warning)", label: "Stale" },
  unavailable: { bg: "rgba(181,60,41,0.12)", color: "var(--danger)", label: "Unavailable" },
};

export function BrowserViewer({
  runId,
  currentStepLabel,
  statusLabel,
  streamStatus,
  streamIssue,
  streamAgeSeconds,
  latestFrameAt,
}: BrowserViewerProps) {
  const [streamReloadKey, setStreamReloadKey] = useState(0);
  const [imageError, setImageError] = useState(false);

  const streamTone = STREAM_STYLES[streamStatus];
  const streamUrl = useMemo(
    () => `${getApiBase()}/api/runs/${runId}/browser-stream?reload=${streamReloadKey}`,
    [runId, streamReloadKey],
  );

  const showFallback = imageError || streamStatus === "unavailable";

  return (
    <section className="panel flex h-full min-h-[40rem] min-w-0 flex-col overflow-hidden lg:min-h-0">
      <div className="flex items-center justify-between gap-3 border-b border-black/5 px-4 py-3 sm:px-5">
        <div>
          <p className="eyebrow">Live Browser</p>
          <p className="mt-1 text-sm font-medium text-muted">{currentStepLabel}</p>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <div className="status-pill bg-[rgba(0,104,255,0.1)] text-[var(--accent-strong)]">
            <span>•</span>
            {statusLabel}
          </div>
          <div
            className="status-pill"
            style={{ backgroundColor: streamTone.bg, color: streamTone.color }}
          >
            <span>•</span>
            {streamTone.label}
          </div>
        </div>
      </div>

      <div className="flex flex-wrap gap-2 border-b border-black/5 px-4 py-3 text-sm text-muted sm:px-5">
        <div className="rounded-full border border-black/6 bg-white px-3 py-1">
          Stream age:{" "}
          <span className="font-medium text-foreground">
            {streamAgeSeconds === null ? "n/a" : `${streamAgeSeconds.toFixed(1)}s`}
          </span>
        </div>
        <div className="rounded-full border border-black/6 bg-white px-3 py-1">
          Last frame:{" "}
          <span className="font-medium text-foreground">{latestFrameAt ?? "not captured yet"}</span>
        </div>
        {streamIssue ? (
          <div className="rounded-full border border-[rgba(181,60,41,0.14)] bg-[rgba(181,60,41,0.05)] px-3 py-1 text-[var(--danger)]">
            {streamIssue}
          </div>
        ) : null}
      </div>

      <div className="relative flex min-h-0 flex-1 bg-[linear-gradient(180deg,rgba(24,36,61,0.04),rgba(24,36,61,0.02))] p-2 sm:p-3">
        <div className="absolute left-4 top-4 z-10 rounded-full bg-white/85 px-3 py-1 text-xs font-bold uppercase tracking-[0.16em] text-muted shadow-sm">
          Browser feed
        </div>
        <div className="relative flex h-full min-h-[34rem] w-full items-center justify-center overflow-hidden rounded-[1.35rem] border border-black/5 bg-[linear-gradient(180deg,rgba(220,229,214,0.92),rgba(235,240,227,0.98))] lg:min-h-0">
          <img
            alt="Live browser stream"
            className={`h-full w-full object-contain object-top transition-opacity ${showFallback ? "opacity-15" : "opacity-100"}`}
            onError={() => setImageError(true)}
            onLoad={() => setImageError(false)}
            src={streamUrl}
          />

          {showFallback ? (
            <div className="absolute inset-0 flex items-center justify-center bg-[linear-gradient(180deg,rgba(250,248,243,0.92),rgba(250,248,243,0.82))] p-6">
              <div className="max-w-md rounded-[1.25rem] border border-black/6 bg-white/90 px-5 py-5 text-center shadow-sm">
                <p className="eyebrow">Preview Fallback</p>
                <p className="mt-3 text-lg font-bold text-foreground">
                  The live MJPEG feed is not updating right now.
                </p>
                <p className="mt-3 text-sm leading-6 text-muted">
                  {streamIssue ??
                    "The browser session is still running, but the preview stream needs another frame or a reconnect."}
                </p>
                <button
                  className="secondary-button mt-4 px-4 py-2 text-sm"
                  onClick={() => {
                    setImageError(false);
                    setStreamReloadKey((currentKey) => currentKey + 1);
                  }}
                  type="button"
                >
                  Reload preview
                </button>
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </section>
  );
}
