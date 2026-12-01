"""Read-only Docker tools exposed over the Model Context Protocol."""

from __future__ import annotations

import json
from typing import Any

import docker
from mcp.server.fastmcp import FastMCP

from app.secrets import redact_secrets

mcp = FastMCP(
    "dockwatch-docker",
    instructions="Docker inspection only. Never stop, start, restart, create, remove, or modify containers.",
)


def _client() -> docker.DockerClient:
    return docker.from_env(timeout=8)


def _listed_container(client: docker.DockerClient, container_id: str) -> docker.models.containers.Container:
    normalized = container_id.strip()
    if not 12 <= len(normalized) <= 64 or any(char not in "0123456789abcdef" for char in normalized.lower()):
        raise ValueError("Identifiant de conteneur invalide.")
    for container in client.containers.list(all=True):
        if container.id.startswith(normalized):
            return container
    raise ValueError("Conteneur introuvable dans l’inventaire courant.")


@mcp.tool()
def list_containers() -> list[dict[str, Any]]:
    """Liste les conteneurs Docker et leurs états, sans inclure les variables d’environnement."""
    client = _client()
    try:
        result = []
        for container in client.containers.list(all=True):
            attrs = container.attrs
            state = attrs.get("State", {})
            config = attrs.get("Config", {})
            networks = attrs.get("NetworkSettings", {}).get("Networks", {})
            result.append(
                {
                    "id": container.short_id,
                    "name": redact_secrets(container.name),
                    "image": redact_secrets(config.get("Image", "Image inconnue")),
                    "state": state.get("Status", container.status),
                    "exit_code": state.get("ExitCode"),
                    "error": redact_secrets(state.get("Error", "") or ""),
                    "oom_killed": bool(state.get("OOMKilled", False)),
                    "networks": sorted(networks.keys()),
                }
            )
        return result
    finally:
        client.close()


@mcp.tool()
def get_container_logs(container_id: str, tail: int = 100) -> str:
    """Lit les dernières lignes de logs d’un conteneur; limite à 200 lignes et expurge les secrets."""
    line_count = max(1, min(int(tail), 200))
    client = _client()
    try:
        container = _listed_container(client, container_id)
        raw = container.logs(tail=line_count, timestamps=True, stdout=True, stderr=True)
        return redact_secrets(raw.decode("utf-8", errors="replace")[-20000:])
    finally:
        client.close()


@mcp.tool()
def get_container_stats(container_id: str) -> dict[str, Any]:
    """Lit un instantané CPU et mémoire du conteneur; ne modifie pas son état."""
    client = _client()
    try:
        container = _listed_container(client, container_id)
        stats = container.stats(stream=False)
        memory = stats.get("memory_stats", {})
        cpu = stats.get("cpu_stats", {})
        previous_cpu = stats.get("precpu_stats", {})
        cpu_delta = cpu.get("cpu_usage", {}).get("total_usage", 0) - previous_cpu.get("cpu_usage", {}).get("total_usage", 0)
        system_delta = cpu.get("system_cpu_usage", 0) - previous_cpu.get("system_cpu_usage", 0)
        online_cpus = cpu.get("online_cpus") or len(cpu.get("cpu_usage", {}).get("percpu_usage", [])) or 1
        cpu_percent = (cpu_delta / system_delta * online_cpus * 100) if system_delta > 0 else 0.0
        usage = int(memory.get("usage", 0))
        limit = int(memory.get("limit", 0))
        return {
            "container_id": container.short_id,
            "cpu_percent": round(max(0.0, cpu_percent), 2),
            "memory_usage_bytes": usage,
            "memory_limit_bytes": limit,
            "memory_percent": round(usage / limit * 100, 2) if limit else 0.0,
            "raw": json.dumps({"cpu": cpu, "memory": memory}, ensure_ascii=False)[:4000],
        }
    finally:
        client.close()


@mcp.tool()
def get_container_health(container_id: str) -> dict[str, Any]:
    """Lit l’état healthcheck et la politique de redémarrage, sans exposer la configuration du conteneur."""
    client = _client()
    try:
        container = _listed_container(client, container_id)
        attrs = container.attrs
        state = attrs.get("State") or {}
        config = attrs.get("Config") or {}
        host_config = attrs.get("HostConfig") or {}
        restart_policy = host_config.get("RestartPolicy") or {}
        health = state.get("Health") or {}
        return {
            "container_id": container.short_id,
            "name": redact_secrets(container.name),
            "state": state.get("Status", container.status),
            "health_status": health.get("Status", "not_configured"),
            "healthcheck_configured": bool(config.get("Healthcheck")),
            "restart_policy": restart_policy.get("Name") or "no",
            "restart_count": int(attrs.get("RestartCount") or 0),
            "exit_code": state.get("ExitCode"),
            "oom_killed": bool(state.get("OOMKilled", False)),
            "error": redact_secrets(state.get("Error", "") or ""),
        }
    finally:
        client.close()


if __name__ == "__main__":
    mcp.run(transport="stdio")
