export const mockRuns = [
  {
    id: "demo",
    href: "/demo",
    site: "example.com",
    title: "Live browser demo",
    status: "Ready to run",
    summary:
      "Use this as the fastest path into the console while the full planner is still being built.",
    steps: "4 guided steps",
    time: "Now",
    preview: ["active", "neutral", "warning"] as const,
    statusTone: {
      background: "rgba(0,104,255,0.12)",
      foreground: "var(--accent-strong)",
      icon: "●",
    },
  },
  {
    id: "scan-signup",
    href: "/new-test",
    site: "acme.test",
    title: "Signup flow scan",
    status: "Completed",
    summary:
      "The agent reached the pricing step, captured the page state, and logged the exit point.",
    steps: "7 steps",
    time: "8m ago",
    preview: ["neutral", "active", "neutral"] as const,
    statusTone: {
      background: "rgba(13,138,96,0.12)",
      foreground: "var(--success)",
      icon: "●",
    },
  },
  {
    id: "billing-check",
    href: "/new-test",
    site: "billing.example",
    title: "Billing entry check",
    status: "Paused",
    summary:
      "The run stopped before submit so a human could inspect the final state and intervene.",
    steps: "5 steps",
    time: "21m ago",
    preview: ["warning", "neutral", "neutral"] as const,
    statusTone: {
      background: "rgba(184,108,17,0.12)",
      foreground: "var(--warning)",
      icon: "●",
    },
  },
];
