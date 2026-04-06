import { clampMaxAgentSteps, DEFAULT_MAX_AGENT_STEPS } from "./agent-settings";

export const SAVED_AGENT_CONFIG_KEY = "sentinel.saved-agent-config.v1";

export type SavedAgentConfig = {
  plannerProvider: "heuristic" | "openai" | "anthropic";
  plannerModel: string;
  plannerApiKey: string;
  credentialsHint: string;
  customMaxAgentSteps: boolean;
  maxAgentSteps: number;
};

export function loadSavedAgentConfig(): SavedAgentConfig | null {
  if (typeof window === "undefined") {
    return null;
  }

  try {
    const raw = window.localStorage.getItem(SAVED_AGENT_CONFIG_KEY);
    if (!raw) {
      return null;
    }

    const parsed = JSON.parse(raw) as Partial<SavedAgentConfig>;
    const plannerProvider =
      parsed.plannerProvider === "openai" || parsed.plannerProvider === "anthropic"
        ? parsed.plannerProvider
        : "heuristic";
    const customMaxAgentSteps = parsed.customMaxAgentSteps === true;
    const maxAgentSteps =
      typeof parsed.maxAgentSteps === "number"
        ? clampMaxAgentSteps(parsed.maxAgentSteps)
        : DEFAULT_MAX_AGENT_STEPS;

    return {
      plannerProvider,
      plannerModel: typeof parsed.plannerModel === "string" ? parsed.plannerModel : "",
      plannerApiKey: typeof parsed.plannerApiKey === "string" ? parsed.plannerApiKey : "",
      credentialsHint: typeof parsed.credentialsHint === "string" ? parsed.credentialsHint : "",
      customMaxAgentSteps,
      maxAgentSteps,
    };
  } catch {
    return null;
  }
}

export function saveAgentConfig(config: SavedAgentConfig) {
  if (typeof window === "undefined") {
    return;
  }

  window.localStorage.setItem(SAVED_AGENT_CONFIG_KEY, JSON.stringify(config));
}

export function clearSavedAgentConfig() {
  if (typeof window === "undefined") {
    return;
  }

  window.localStorage.removeItem(SAVED_AGENT_CONFIG_KEY);
}
