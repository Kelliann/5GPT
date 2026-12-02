const allowedDockerTools = new Set([
  "docker_list_containers",
  "docker_get_container_logs",
  "docker_get_container_stats",
  "docker_get_container_health",
]);

export default function registerReadOnlyHook(pi, emitTrace = () => {}) {
  pi.on("tool_call", async (event) => {
    const toolName = typeof event.toolName === "string" ? event.toolName : "";
    if (toolName.startsWith("docker_") && !allowedDockerTools.has(toolName)) {
      emitTrace({
        type: "hook_check",
        hook: "pi_readonly_hook",
        tool: toolName,
        decision: "blocked",
        reason: "Docker tools are restricted to read-only inspection.",
      });
      return { block: true, reason: "Docker tools are restricted to read-only inspection." };
    }
    if (!toolName.startsWith("docker_")) return;
    emitTrace({
      type: "hook_check",
      hook: "pi_readonly_hook",
      tool: toolName,
      decision: "allowed",
    });
  });
}
