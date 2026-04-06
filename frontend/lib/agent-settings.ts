export const MIN_MAX_AGENT_STEPS = 4;
export const MAX_MAX_AGENT_STEPS = 20;
export const DEFAULT_MAX_AGENT_STEPS = 10;

export function clampMaxAgentSteps(value: number) {
  if (!Number.isFinite(value)) {
    return DEFAULT_MAX_AGENT_STEPS;
  }

  return Math.min(MAX_MAX_AGENT_STEPS, Math.max(MIN_MAX_AGENT_STEPS, Math.round(value)));
}
