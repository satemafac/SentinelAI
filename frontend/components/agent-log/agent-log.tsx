import type { RunLogItem } from "@/lib/types";

type AgentLogProps = {
  items: RunLogItem[];
};

const LEVEL_STYLES: Record<RunLogItem["level"], { bg: string; text: string }> = {
  info: {
    bg: "rgba(0,104,255,0.08)",
    text: "var(--accent-strong)",
  },
  success: {
    bg: "rgba(13,138,96,0.12)",
    text: "var(--success)",
  },
  warning: {
    bg: "rgba(184,108,17,0.12)",
    text: "var(--warning)",
  },
  error: {
    bg: "rgba(181,60,41,0.12)",
    text: "var(--danger)",
  },
};

function buildMetadataTags(metadata: Record<string, unknown> | null | undefined): string[] {
  if (!metadata) {
    return [];
  }

  const tags: string[] = [];
  const addTag = (label: string, value: unknown) => {
    if (value === null || value === undefined || value === "") {
      return;
    }
    tags.push(`${label}: ${String(value)}`);
  };

  addTag("event", metadata.event);
  addTag("phase", metadata.phase);
  addTag("status", metadata.status);
  addTag("latency", typeof metadata.latency_ms === "number" ? `${metadata.latency_ms}ms` : metadata.latency_ms);
  addTag("duration", typeof metadata.duration_ms === "number" ? `${metadata.duration_ms}ms` : metadata.duration_ms);
  addTag("action", metadata.action);
  addTag("target", metadata.target);
  addTag("intent", metadata.intent);
  addTag("mode", metadata.failure_mode);
  addTag("playbook", metadata.playbook);
  addTag("strategy", metadata.strategy);
  addTag("recovery", metadata.recovery_attempt);
  addTag("selector", metadata.selector);
  addTag(
    "fallback",
    typeof metadata.fallback_depth === "number" ? metadata.fallback_depth : metadata.fallback_depth
  );
  addTag("submitted", metadata.submitted === true ? "yes" : metadata.submitted === false ? "no" : null);
  addTag("result", metadata.selected_result);
  addTag("reason", metadata.reason);
  addTag("failure", metadata.category);

  return tags.slice(0, 6);
}

export function AgentLog({ items }: AgentLogProps) {
  const newestFirstItems = [...items].reverse();

  return (
    <section className="panel flex h-full min-h-[28rem] flex-col overflow-hidden lg:min-h-0">
      <div className="border-b border-black/5 px-4 py-3 sm:px-5">
        <p className="eyebrow">Agent Activity</p>
        <p className="mt-1 text-sm text-muted">
          The log is written for scanning, not for forensic reading. Newest updates stay on top.
        </p>
      </div>

      <div
        aria-live="polite"
        className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-4"
        role="log"
      >
        {newestFirstItems.map((item) => {
          const tone = LEVEL_STYLES[item.level];
          const metadataTags = buildMetadataTags(item.metadata ?? null);

          return (
            <article
              key={item.id}
              className="rounded-2xl border border-black/5 bg-white/70 px-3 py-3"
            >
              <div className="flex items-center justify-between gap-3">
                <span
                  className="status-pill"
                  style={{ backgroundColor: tone.bg, color: tone.text }}
                >
                  {item.level}
                </span>
                <time className="font-mono text-xs text-muted">{item.timestamp}</time>
              </div>
              <p className="mt-3 text-sm leading-6 text-foreground">{item.message}</p>
              {metadataTags.length ? (
                <div className="mt-3 flex flex-wrap gap-2">
                  {metadataTags.map((tag) => (
                    <span
                      key={`${item.id}-${tag}`}
                      className="rounded-full border border-black/6 bg-[rgba(24,36,61,0.05)] px-2.5 py-1 font-mono text-[0.68rem] text-muted"
                    >
                      {tag}
                    </span>
                  ))}
                </div>
              ) : null}
            </article>
          );
        })}
      </div>
    </section>
  );
}
