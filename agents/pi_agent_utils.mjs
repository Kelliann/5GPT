export const DEFAULT_AGENT_MODEL = "nvidia/nemotron-3.5-lightning:free";
export const MAX_AGENT_OUTPUT_TOKENS = 512;
const OPENROUTER_IN_FLIGHT_RETRY_DELAYS_MS = [2000, 5000];

export function resolveAgentModelId(requestedModel) {
  return requestedModel && requestedModel !== "auto" ? requestedModel : DEFAULT_AGENT_MODEL;
}

export async function retryOpenRouterInFlight(operation, { onRetry = () => {}, sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)) } = {}) {
  let retry = 0;
  while (true) {
    try {
      return await operation();
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      if (!detail.includes("in_flight_budget_exhausted") || retry >= OPENROUTER_IN_FLIGHT_RETRY_DELAYS_MS.length) {
        throw error;
      }
      const delayMs = OPENROUTER_IN_FLIGHT_RETRY_DELAYS_MS[retry];
      retry += 1;
      onRetry(retry, delayMs);
      await sleep(delayMs);
    }
  }
}

export function limitAgentModelOutput(model) {
  return {
    ...model,
    maxTokens: Math.min(model.maxTokens || MAX_AGENT_OUTPUT_TOKENS, MAX_AGENT_OUTPUT_TOKENS),
  };
}
