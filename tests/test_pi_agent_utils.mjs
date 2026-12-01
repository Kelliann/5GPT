import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_AGENT_MODEL,
  MAX_AGENT_OUTPUT_TOKENS,
  limitAgentModelOutput,
  resolveAgentModelId,
  retryOpenRouterInFlight,
} from "../agents/pi_agent_utils.mjs";

test("uses Nemotron as the default agent model and respects explicit selections", () => {
  assert.equal(DEFAULT_AGENT_MODEL, "nvidia/nemotron-3.5-lightning:free");
  assert.equal(resolveAgentModelId("auto"), DEFAULT_AGENT_MODEL);
  assert.equal(resolveAgentModelId(""), DEFAULT_AGENT_MODEL);
  assert.equal(resolveAgentModelId("openrouter/other-model"), "openrouter/other-model");
});

test("caps oversized model output to the affordable token budget", () => {
  const original = { id: "openrouter/model", maxTokens: 128000 };
  const limited = limitAgentModelOutput(original);

  assert.equal(MAX_AGENT_OUTPUT_TOKENS, 512);
  assert.equal(limited.maxTokens, 512);
  assert.equal(original.maxTokens, 128000);
});

test("preserves models with a smaller output limit", () => {
  const limited = limitAgentModelOutput({ id: "openrouter/small", maxTokens: 256 });

  assert.equal(limited.maxTokens, 256);
});

test("retries only OpenRouter in-flight budget failures with bounded delays", async () => {
  let attempts = 0;
  const delays = [];
  const result = await retryOpenRouterInFlight(
    async () => {
      attempts += 1;
      if (attempts < 3) throw new Error('402 {"error_type":"payment_required","reason":"in_flight_budget_exhausted"}');
      return "recovered";
    },
    { sleep: async (delayMs) => delays.push(delayMs) },
  );

  assert.equal(result, "recovered");
  assert.equal(attempts, 3);
  assert.deepEqual(delays, [2000, 5000]);
});

test("does not retry unrelated provider failures", async () => {
  let attempts = 0;
  await assert.rejects(
    retryOpenRouterInFlight(async () => {
      attempts += 1;
      throw new Error("invalid_api_key");
    }, { sleep: async () => assert.fail("Unexpected retry") }),
    /invalid_api_key/,
  );
  assert.equal(attempts, 1);
});
