---
name: docker-health-diagnostics
description: Diagnose unhealthy containers and restart loops using read-only Docker healthcheck and restart metadata.
---

# Docker health and restart diagnostics

- Start with `list_containers` and identify the target by its listed container ID.
- Use `get_container_health` to check health status, restart policy/count, exit code, and OOM state.
- Use `get_container_logs` for recent output and `get_container_stats` only when resource pressure is relevant.
- Distinguish observed state from likely cause; a failing healthcheck alone does not prove why the application is unhealthy.
- Do not request environment variables, secrets, or full container inspection.
- Docker is read-only: recommend operator checks, but never start, stop, restart, or change a container.
