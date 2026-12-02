import assert from "node:assert/strict";
import test from "node:test";
import registerReadOnlyHook from "../agents/pi_readonly_hook.mjs";

test("reports the read-only hook decision for allowed Docker tools", async () => {
  let handler;
  const traces = [];
  registerReadOnlyHook({ on: (name, callback) => { if (name === "tool_call") handler = callback; } }, (event) => traces.push(event));

  const result = await handler({ toolName: "docker_get_container_logs" });

  assert.equal(result, undefined);
  assert.deepEqual(traces, [{
    type: "hook_check",
    hook: "pi_readonly_hook",
    tool: "docker_get_container_logs",
    decision: "allowed",
  }]);
});

test("blocks and reports Docker tools outside the read-only allowlist", async () => {
  let handler;
  const traces = [];
  registerReadOnlyHook({ on: (name, callback) => { if (name === "tool_call") handler = callback; } }, (event) => traces.push(event));

  const result = await handler({ toolName: "docker_restart_container" });

  assert.equal(result.block, true);
  assert.equal(result.reason, "Docker tools are restricted to read-only inspection.");
  assert.equal(traces[0].decision, "blocked");
  assert.equal(traces[0].tool, "docker_restart_container");
});

test("does not emit hook events for unrelated tools", async () => {
  let handler;
  const traces = [];
  registerReadOnlyHook({ on: (name, callback) => { if (name === "tool_call") handler = callback; } }, (event) => traces.push(event));

  await handler({ toolName: "read_file" });

  assert.deepEqual(traces, []);
});
