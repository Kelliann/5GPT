"""Explicit, user-initiated container restarts and read-only health diagnostics."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import docker
from docker.errors import APIError, DockerException, NotFound

from app.secrets import redact_secrets

_CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$")


class ContainerIdentifierError(ValueError):
    """A container identifier is malformed or does not match an inventory entry."""


class ContainerControlError(Exception):
    """A Docker operation failed with a safe, user-visible error."""


class ContainerNotFoundError(ContainerControlError):
    """The requested container is not in the current Docker inventory."""


def _client() -> docker.DockerClient:
    return docker.from_env(timeout=8)


def _normalize_container_id(container_id: str) -> str:
    normalized = container_id.strip().lower()
    if not _CONTAINER_ID.fullmatch(normalized):
        raise ContainerIdentifierError("Identifiant de conteneur invalide.")
    return normalized


def _listed_container(client: docker.DockerClient, container_id: str) -> Any:
    normalized = _normalize_container_id(container_id)
    matches = [
        container
        for container in client.containers.list(all=True)
        if container.id.lower().startswith(normalized)
    ]
    if not matches:
        raise ContainerNotFoundError("Conteneur introuvable dans l’inventaire courant.")
    if len(matches) > 1:
        raise ContainerIdentifierError("Identifiant de conteneur ambigu.")
    return matches[0]


def _safe_docker_error(error: Exception) -> str:
    detail = getattr(error, "explanation", None) or str(error)
    return redact_secrets(str(detail)).strip()[:300] or "Erreur Docker non détaillée."


def _health_summary(state: str, health_status: str, configured: bool, exit_code: Any, oom_killed: bool) -> str:
    if oom_killed:
        return "Le conteneur a été arrêté après un dépassement mémoire (OOM)."
    if state in {"exited", "dead"}:
        if isinstance(exit_code, int) and exit_code != 0:
            return f"Le conteneur est arrêté avec le code de sortie {exit_code}."
        return "Le conteneur est arrêté."
    if state == "created":
        return "Le conteneur est créé mais n’a pas encore démarré."
    if not configured:
        return "Le conteneur est actif, mais aucun healthcheck Docker n’est configuré."
    if health_status == "healthy":
        return "Le healthcheck Docker indique que le conteneur est sain."
    if health_status == "unhealthy":
        return "Le healthcheck Docker signale un problème; consultez les journaux du conteneur."
    if health_status == "starting":
        return "Le healthcheck Docker est encore en phase de démarrage."
    return "Le healthcheck Docker ne fournit pas encore de résultat."


def container_health_diagnosis(container: Any) -> dict[str, Any]:
    attrs = container.attrs or {}
    state_data = attrs.get("State") or {}
    config = attrs.get("Config") or {}
    state = str(state_data.get("Status") or container.status or "unknown")
    healthcheck = config.get("Healthcheck") or {}
    healthcheck_configured = bool(healthcheck.get("Test")) and healthcheck.get("Test") != ["NONE"]
    health = state_data.get("Health") or {}
    health_status = str(health.get("Status") or "unknown") if healthcheck_configured else "not_configured"
    logs = health.get("Log") or []
    latest_check = logs[-1] if logs and isinstance(logs[-1], dict) else {}
    exit_code = state_data.get("ExitCode")
    oom_killed = bool(state_data.get("OOMKilled", False))

    return {
        "container_id": container.short_id,
        "name": redact_secrets(container.name),
        "state": state,
        "health_status": health_status,
        "healthcheck_configured": healthcheck_configured,
        "healthcheck_last_run_at": latest_check.get("End"),
        "healthcheck_last_exit_code": latest_check.get("ExitCode"),
        "restart_count": int(attrs.get("RestartCount") or 0),
        "exit_code": exit_code,
        "oom_killed": oom_killed,
        "summary": _health_summary(state, health_status, healthcheck_configured, exit_code, oom_killed),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def diagnose_container_health(container_id: str) -> dict[str, Any]:
    client = None
    try:
        normalized_id = _normalize_container_id(container_id)
        client = _client()
        container = _listed_container(client, normalized_id)
        container.reload()
        return container_health_diagnosis(container)
    except ContainerIdentifierError:
        raise
    except NotFound as error:
        raise ContainerNotFoundError("Conteneur introuvable dans l’inventaire courant.") from error
    except (APIError, DockerException) as error:
        raise ContainerControlError(f"Impossible d’obtenir le diagnostic Docker : {_safe_docker_error(error)}") from error
    finally:
        if client is not None:
            client.close()


def restart_container(container_id: str) -> dict[str, Any]:
    client = None
    try:
        normalized_id = _normalize_container_id(container_id)
        client = _client()
        container = _listed_container(client, normalized_id)
        container.reload()
        state = (container.attrs.get("State") or {}).get("Status", container.status)
        if state in {"running", "paused"}:
            container.restart(timeout=10)
            action = "restarted"
        else:
            container.start()
            action = "started"
        container.reload()
        return {
            "container_id": container.short_id,
            "name": redact_secrets(container.name),
            "state": (container.attrs.get("State") or {}).get("Status", container.status),
            "action": action,
        }
    except ContainerIdentifierError:
        raise
    except NotFound as error:
        raise ContainerNotFoundError("Conteneur introuvable dans l’inventaire courant.") from error
    except (APIError, DockerException) as error:
        raise ContainerControlError(f"Impossible de relancer le conteneur : {_safe_docker_error(error)}") from error
    finally:
        if client is not None:
            client.close()
