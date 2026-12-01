const allowedDockerTools = new Set([
  "docker_list_containers",
  "docker_get_container_logs",
  "docker_get_container_stats",
  "docker_get_container_health",
]);

export default function registerReadOnlyHook(pi) {
  pi.on("tool_call", async (event) => {
    const toolName = typeof event.toolName === "string" ? event.toolName : "";
    if (toolName.startsWith("docker_") && !allowedDockerTools.has(toolName)) {
      return { block: true, reason: "Docker tools are restricted to read-only inspection." };
    }
  });
}
