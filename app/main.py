"""API locale de supervision, d'incidents et de démonstration."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import ipaddress
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.agent_profiles import AgentProfileStoreError, AgentProfileVault
from app.config import settings
from app.container_controls import (
    ContainerControlError,
    ContainerIdentifierError,
    ContainerNotFoundError,
    diagnose_container_health,
    restart_container as restart_docker_container,
)
from app.container_deployment import ContainerDeploymentError, deploy_docker_hub_image, normalize_docker_hub_image
from app.docker_hub_publish import (
    DockerHubPublishError,
    _MAX_ARCHIVE_BYTES,
    publish_docker_hub_project,
)
from app.docker_monitor import DockerMonitor
from app.discord_webhook import DiscordWebhookNotifier
from app.incidents import IncidentEngine, now_utc
from app.secrets import contains_private_information, redact_secrets
from app.storage import Storage

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_AGENT_NODE_PACKAGES = ("@earendil-works/pi-coding-agent", "typebox")
DEFAULT_AGENT_MODEL = "nvidia/nemotron-3.5-lightning:free"
monitor = DockerMonitor(settings.docker_poll_interval_seconds)
storage = Storage(settings.database_path, settings.incident_retention_days)
engine = IncidentEngine(storage, settings.incident_dedup_window_seconds)
subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
analysis_tasks: dict[str, asyncio.Task[None]] = {}
agent_connections: list[dict[str, str]] = [
    {"provider": "openrouter", "model": DEFAULT_AGENT_MODEL, "api_key": ""},
    {"provider": "openrouter", "model": DEFAULT_AGENT_MODEL, "api_key": ""},
]
agent_profile_vault = AgentProfileVault()
active_agent_profile: str | None = None
agent_profile_load_error: str | None = None
agent_runs: dict[str, dict[str, Any]] = {}
agent_tasks: dict[str, asyncio.Task[None]] = {}
discord_notifier = DiscordWebhookNotifier(settings.discord_webhook_url)
discord_notification_tasks: set[asyncio.Task[None]] = set()
docker_hub_publish_lock = asyncio.Lock()


class AgentConnectionInput(BaseModel):
    provider: Literal["openrouter"]
    model: str = Field(default=DEFAULT_AGENT_MODEL, max_length=120)
    api_key: str = Field(default="", max_length=1000)


class AgentConfigInput(BaseModel):
    coordinator: AgentConnectionInput
    specialist: AgentConnectionInput


class AgentProfileInput(AgentConfigInput):
    name: str = Field(min_length=1, max_length=64)


class AgentProfileActivateInput(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class AgentChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class AgentQuestionInput(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    role: Literal["orchestrator", "specialist"] = "orchestrator"
    history: list[AgentChatMessage] = Field(default_factory=list, max_length=12)


class ContainerDeployInput(BaseModel):
    image: str = Field(min_length=1, max_length=255)

    @field_validator("image")
    @classmethod
    def validate_docker_hub_image(cls, value: str) -> str:
        return normalize_docker_hub_image(value)


def publish(event: dict[str, Any]) -> None:
    for queue in tuple(subscribers):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            # Drop one stale message to keep a slow UI from growing memory.
            try:
                queue.get_nowait()
                queue.put_nowait(event)
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass


async def run_analysis(incident_id: str) -> None:
    incident = storage.get_incident(incident_id)
    if incident is None:
        return
    storage.update_incident(incident_id, status="analyse_en_cours")
    publish({"type": "incident_status", "data": {"id": incident_id, "status": "analyse_en_cours"}})
    try:
        # The provider contract is synchronous, so isolate potentially slow HTTP.
        from app.analysis import get_analyzer

        analyzer = get_analyzer()
        result = await asyncio.to_thread(analyzer.analyze, incident)
        storage.save_analysis(incident_id, dict(result), "analysé")
        publish({"type": "analysis", "data": {"incident_id": incident_id, "analysis": dict(result)}})
    except Exception:
        # Exception text can contain request details or secrets; expose a safe,
        # stable message while preserving the incident and supervisor loop.
        storage.update_incident(
            incident_id,
            status="analyse_en_échec",
            analysis_error="Analyse indisponible. Vérifiez la configuration du fournisseur.",
        )
        publish({"type": "incident_status", "data": {"id": incident_id, "status": "analyse_en_échec"}})
    finally:
        analysis_tasks.pop(incident_id, None)


def schedule_analysis(incident_id: str) -> None:
    current = analysis_tasks.get(incident_id)
    if current and not current.done():
        return
    analysis_tasks[incident_id] = asyncio.create_task(run_analysis(incident_id))


def schedule_discord_notification(incident: dict[str, Any]) -> None:
    if not discord_notifier.enabled:
        return
    task = asyncio.create_task(discord_notifier.notify_incident(incident))
    discord_notification_tasks.add(task)
    task.add_done_callback(discord_notification_tasks.discard)


async def supervise() -> None:
    while True:
        await monitor.refresh()
        if monitor.connected:
            for event in engine.observe(monitor.containers, monitor.last_checked_at or now_utc()):
                publish(event)
                if event["type"] == "incident":
                    schedule_analysis(event["data"]["id"])
                    schedule_discord_notification(event["data"])
        await asyncio.sleep(monitor.poll_interval_seconds)


@asynccontextmanager
async def lifespan(_: FastAPI):
    storage.initialize()
    _load_active_agent_profile()
    task = None if settings.app_mode == "simulated" else asyncio.create_task(supervise())
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        for analysis_task in tuple(analysis_tasks.values()):
            analysis_task.cancel()
        for agent_task in tuple(agent_tasks.values()):
            agent_task.cancel()
        for discord_task in tuple(discord_notification_tasks):
            discord_task.cancel()
        if analysis_tasks:
            await asyncio.gather(*analysis_tasks.values(), return_exceptions=True)
        if agent_tasks:
            await asyncio.gather(*agent_tasks.values(), return_exceptions=True)
        if discord_notification_tasks:
            await asyncio.gather(*discord_notification_tasks, return_exceptions=True)
        monitor.close()


app = FastAPI(
    title="Supervision Docker",
    description="Surveillance locale Docker avec historique et analyse d'incidents.",
    version="0.2.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=settings.static_dir), name="static")


def _authentication_is_configured() -> bool:
    if not settings.auth_password:
        return True
    return (
        bool(settings.auth_username)
        and ":" not in settings.auth_username
        and len(settings.auth_password) >= 16
    )


def _basic_auth_matches(header: str | None) -> bool:
    if not header or len(header) > 2048:
        return False
    scheme, separator, encoded_credentials = header.partition(" ")
    if scheme.lower() != "basic" or not separator:
        return False
    try:
        credentials = base64.b64decode(encoded_credentials, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    supplied_username, separator, supplied_password = credentials.partition(":")
    username_matches = hmac.compare_digest(
        supplied_username.encode("utf-8"),
        settings.auth_username.encode("utf-8"),
    )
    password_matches = hmac.compare_digest(
        supplied_password.encode("utf-8"),
        settings.auth_password.encode("utf-8"),
    )
    return bool(separator) & username_matches & password_matches


def _request_origin_matches(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    try:
        parsed_origin = urlsplit(origin)
        origin_port = parsed_origin.port or (443 if parsed_origin.scheme == "https" else 80)
        request_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        return (
            parsed_origin.scheme == request.url.scheme
            and parsed_origin.hostname == request.url.hostname
            and origin_port == request_port
            and parsed_origin.username is None
            and parsed_origin.password is None
        )
    except ValueError:
        return False


def _request_server_is_loopback(request: Request) -> bool:
    server = request.scope.get("server")
    return bool(server) and _is_loopback_host(str(server[0]))


@app.middleware("http")
async def protect_application(request: Request, call_next):
    response = None
    if request.url.path != "/healthz":
        if not _authentication_is_configured():
            response = JSONResponse(
                {"detail": "APP_AUTH_PASSWORD doit contenir au moins 16 caractères lorsqu’il est défini."},
                status_code=503,
            )
        elif not settings.auth_password and not _request_server_is_loopback(request):
            response = JSONResponse(
                {"detail": "Sans APP_AUTH_PASSWORD, liez l’API à une adresse loopback."},
                status_code=503,
            )
        elif settings.auth_password and not _basic_auth_matches(request.headers.get("authorization")):
            response = JSONResponse(
                {"detail": "Authentification requise."},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="DockWatch", charset="UTF-8"'},
            )

        if response is None and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            fetch_site = request.headers.get("sec-fetch-site", "").lower()
            if not _request_origin_matches(request) or fetch_site == "cross-site":
                response = JSONResponse({"detail": "Requête inter-origine refusée."}, status_code=403)

    if response is None:
        response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
        "form-action 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'"
    )
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(settings.static_dir / "index.html")


@app.get("/healthz", include_in_schema=False)
def readiness(request: Request) -> JSONResponse:
    if not _authentication_is_configured() or (
        not settings.auth_password and not _request_server_is_loopback(request)
    ):
        return JSONResponse({"status": "misconfigured"}, status_code=503)
    return JSONResponse({"status": "ok"})


@app.get("/api/health", tags=["Santé"])
def health() -> dict[str, object]:
    provider = __import__("os").getenv("AI_PROVIDER", "none").strip().lower()
    key_present = bool(__import__("os").getenv("OPENROUTER_API_KEY", "").strip())
    return {
        "status": "ok",
        "application": "Supervision Docker",
        "version": "0.2.0",
        "bind_host": settings.host,
        "mode": settings.app_mode,
        "simulated": settings.app_mode == "simulated",
        "docker": {
            "status": "simulated" if settings.app_mode == "simulated" else ("connected" if monitor.connected else "disconnected"),
            "read_only": False,
            "inventory_read_only": True,
            "last_checked_at": monitor.last_checked_at,
            "error": _safe_docker_error(),
            "poll_interval_seconds": monitor.poll_interval_seconds,
        },
        "mcp": {"read_only": True},
        "container_deployment": {
            "enabled": settings.app_mode != "simulated",
            "user_initiated": True,
            "host_binding": "127.0.0.1",
        },
        "container_controls": {
            "enabled": settings.app_mode != "simulated",
            "user_initiated": True,
            "operations": ["restart", "health_diagnostics"],
        },
        "docker_hub_publish": {
            "enabled": settings.app_mode != "simulated" and _is_loopback_bind_host(),
            "user_initiated": True,
            "credentials_saved": False,
            "build_modes": ["dockerfile", "compose"],
        },
        "ai": {
            "provider": provider if provider in {"none", "openrouter"} else "none",
            "status": ("ready" if key_present else "missing_key") if provider == "openrouter" else "deterministic",
        },
        "auto_remediation": {"enabled": False, "reason": "Les agents restent en lecture seule; les actions Docker exigent une demande explicite dans l’interface."},
        "agents": {"status": "ready" if not _missing_agent_node_packages() else "missing_dependency"},
        "discord": discord_notifier.health(),
    }


@app.get("/api/containers", tags=["Docker"])
def containers() -> dict[str, object]:
    return {
        "docker_status": "simulated" if settings.app_mode == "simulated" else ("connected" if monitor.connected else "disconnected"),
        "last_checked_at": monitor.last_checked_at,
        "error": None if settings.app_mode == "simulated" else _safe_docker_error(),
        "containers": monitor.containers,
    }


@app.get("/api/containers/{container_id}/diagnostics", tags=["Docker"])
async def container_diagnostics(container_id: str) -> dict[str, Any]:
    if settings.app_mode == "simulated":
        raise HTTPException(status_code=409, detail="Les diagnostics Docker sont indisponibles en mode simulation.")
    try:
        return await asyncio.to_thread(diagnose_container_health, container_id)
    except ContainerIdentifierError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ContainerNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ContainerControlError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post("/api/containers/{container_id}/restart", tags=["Docker"])
async def restart_container(container_id: str) -> dict[str, Any]:
    if settings.app_mode == "simulated":
        raise HTTPException(status_code=409, detail="La relance Docker est désactivée en mode simulation.")
    try:
        result = await asyncio.to_thread(restart_docker_container, container_id)
    except ContainerIdentifierError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ContainerNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ContainerControlError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    await monitor.refresh()
    publish({"type": "container_restarted", "data": result})
    return result


@app.post("/api/containers/deploy", tags=["Docker"])
async def deploy_container(request: ContainerDeployInput) -> dict[str, Any]:
    if settings.app_mode == "simulated":
        raise HTTPException(status_code=409, detail="Le déploiement Docker est désactivé en mode simulation.")
    try:
        result = await asyncio.to_thread(deploy_docker_hub_image, request.image)
    except ContainerDeploymentError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    await monitor.refresh()
    publish({"type": "container_deployed", "data": result})
    return result


@app.post("/api/docker/publish", tags=["Docker Hub"])
async def publish_docker_hub_image(
    request: Request,
    archive: UploadFile = File(...),
    build_mode: Literal["dockerfile", "compose"] = Form(...),
    dockerfile_path: str = Form(default="Dockerfile", max_length=240),
    compose_path: str = Form(default="compose.yaml", max_length=240),
    username: str = Form(..., min_length=1, max_length=128),
    namespace: str = Form(..., min_length=1, max_length=128),
    repository: str = Form(..., min_length=1, max_length=255),
    tag: str = Form(default="latest", min_length=1, max_length=128),
    access_token: str = Form(..., min_length=1, max_length=1000),
    confirmed: bool = Form(default=False),
) -> dict[str, Any]:
    if settings.app_mode == "simulated":
        raise HTTPException(status_code=409, detail="La publication Docker Hub est désactivée en mode simulation.")
    if not _is_loopback_bind_host():
        raise HTTPException(status_code=403, detail="La publication Docker Hub exige une API liée à une adresse locale.")
    if not _same_loopback_origin(request):
        raise HTTPException(status_code=403, detail="La publication doit être lancée depuis l’interface locale DockWatch.")
    if not confirmed:
        raise HTTPException(status_code=422, detail="Confirmez la construction et la publication avant de continuer.")

    try:
        archive_bytes = await archive.read(_MAX_ARCHIVE_BYTES + 1)
    finally:
        await archive.close()
    if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
        raise HTTPException(status_code=413, detail="L’archive ZIP dépasse la limite de 50 Mo.")

    async with docker_hub_publish_lock:
        try:
            return await asyncio.to_thread(
                publish_docker_hub_project,
                archive_bytes,
                build_mode=build_mode,
                dockerfile_path=dockerfile_path,
                compose_path=compose_path,
                username=username,
                namespace=namespace,
                repository=repository,
                tag=tag,
                access_token=access_token,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DockerHubPublishError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error


@app.get("/api/incidents", tags=["Incidents"])
def list_incidents(limit: int = Query(50, ge=1, le=200)) -> dict[str, object]:
    return {"incidents": storage.list_incidents(limit)}


@app.get("/api/incidents/{incident_id}", tags=["Incidents"])
def incident_detail(incident_id: str) -> dict[str, Any]:
    incident = storage.get_incident(incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident introuvable")
    incident["events"] = storage.events_for(incident["container_id"])
    return incident


@app.post("/api/incidents/{incident_id}/reanalyze", tags=["Incidents"])
async def reanalyze(incident_id: str) -> dict[str, str]:
    if storage.get_incident(incident_id) is None:
        raise HTTPException(status_code=404, detail="Incident introuvable")
    schedule_analysis(incident_id)
    return {"incident_id": incident_id, "status": "analyse_en_cours"}


def _safe_docker_error() -> str | None:
    """Never return raw SDK exceptions, which may embed a connection URI."""
    return "Connexion au moteur Docker indisponible" if monitor.error else None


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_loopback_bind_host() -> bool:
    return _is_loopback_host(getattr(settings, "host", "127.0.0.1"))


def _same_loopback_origin(request: Request) -> bool:
    if not _is_loopback_host(request.url.hostname):
        return False
    server = request.scope.get("server")
    if not server or not _is_loopback_host(str(server[0])):
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    try:
        parsed_origin = urlsplit(origin)
        origin_port = parsed_origin.port or (443 if parsed_origin.scheme == "https" else 80)
        request_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        return (
            parsed_origin.scheme == request.url.scheme
            and _is_loopback_host(parsed_origin.hostname)
            and parsed_origin.hostname == request.url.hostname
            and origin_port == request_port
        )
    except ValueError:
        return False


def _missing_agent_node_packages() -> list[str]:
    node_modules = PROJECT_ROOT / "node_modules"
    return [package for package in _AGENT_NODE_PACKAGES if not (node_modules / package).is_dir()]


def _shared_openrouter_connections(
    requested: list[dict[str, str]],
    previous: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    if any(connection["provider"] != "openrouter" for connection in requested):
        raise HTTPException(status_code=422, detail="Les deux agents doivent utiliser OpenRouter.")
    supplied_keys = {connection["api_key"].strip() for connection in requested if connection["api_key"].strip()}
    if len(supplied_keys) > 1:
        raise HTTPException(status_code=422, detail="Saisissez une seule clé API OpenRouter pour les deux agents.")
    if supplied_keys:
        shared_key = next(iter(supplied_keys))
    else:
        previous_keys = {
            connection["api_key"]
            for connection in previous or []
            if connection["provider"] == "openrouter" and connection["api_key"]
        }
        if len(previous_keys) > 1:
            raise HTTPException(
                status_code=409,
                detail="Les agents utilisent encore deux clés distinctes. Saisissez une clé OpenRouter unique pour les migrer.",
            )
        shared_key = next(iter(previous_keys), "")
    return [
        {"provider": "openrouter", "model": connection["model"].strip() or DEFAULT_AGENT_MODEL, "api_key": shared_key}
        for connection in requested
    ]


def _profile_connections(profile: dict[str, Any], keys: dict[str, str]) -> list[dict[str, str]]:
    return [
        {
            "provider": profile[role]["provider"],
            "model": profile[role]["model"],
            "api_key": keys[role] if profile[role]["key_configured"] else "",
        }
        for role in ("coordinator", "specialist")
    ]


def _load_active_agent_profile() -> None:
    global active_agent_profile, agent_profile_load_error
    profile = storage.get_active_agent_profile()
    if not profile:
        active_agent_profile = None
        agent_profile_load_error = None
        return
    try:
        keys = agent_profile_vault.load(profile["name"])
    except AgentProfileStoreError:
        active_agent_profile = None
        agent_profile_load_error = "Le profil actif n’a pas pu être lu depuis le trousseau sécurisé du système."
        return
    agent_connections[:] = _profile_connections(profile, keys)
    active_agent_profile = profile["name"]
    agent_profile_load_error = None


def _public_agent_config() -> dict[str, Any]:
    return {
        "coordinator": {
            "provider": agent_connections[0]["provider"],
            "model": agent_connections[0]["model"],
            "key_configured": bool(agent_connections[0]["api_key"]),
        },
        "specialist": {
            "provider": agent_connections[1]["provider"],
            "model": agent_connections[1]["model"],
            "key_configured": bool(agent_connections[1]["api_key"]),
        },
        "shared_key_configured": (
            agent_connections[0]["provider"] == "openrouter"
            and agent_connections[1]["provider"] == "openrouter"
            and bool(agent_connections[0]["api_key"])
            and agent_connections[0]["api_key"] == agent_connections[1]["api_key"]
        ),
        "active_profile": active_agent_profile,
        "profile_error": agent_profile_load_error,
        "key_storage": "system_keyring" if active_agent_profile else "memory_only",
    }


@app.get("/api/agent/config", tags=["Agents"])
def get_agent_config() -> dict[str, Any]:
    return _public_agent_config()


@app.put("/api/agent/config", tags=["Agents"])
def update_agent_config(request: AgentConfigInput) -> dict[str, Any]:
    global active_agent_profile, agent_profile_load_error
    agent_connections[:] = _shared_openrouter_connections(
        [request.coordinator.model_dump(), request.specialist.model_dump()],
        agent_connections,
    )
    active_agent_profile = None
    agent_profile_load_error = None
    return _public_agent_config()


@app.get("/api/agent/profiles", tags=["Agents"])
def get_agent_profiles() -> dict[str, Any]:
    try:
        agent_profile_vault.ensure_available()
        storage_available = True
    except AgentProfileStoreError:
        storage_available = False
    return {
        "profiles": storage.list_agent_profiles(),
        "active_profile": active_agent_profile,
        "storage_available": storage_available,
    }


@app.post("/api/agent/profiles", tags=["Agents"])
def save_agent_profile(request: AgentProfileInput) -> dict[str, Any]:
    global active_agent_profile, agent_profile_load_error
    name = request.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Le nom du profil ne peut pas être vide.")
    try:
        agent_profile_vault.ensure_available()
        existing = storage.get_agent_profile(name)
        previous_connections = None
        if existing:
            previous_keys = (
                agent_profile_vault.load(name)
                if any(existing[role]["key_configured"] for role in ("coordinator", "specialist"))
                else {"coordinator": "", "specialist": ""}
            )
            previous_connections = _profile_connections(existing, previous_keys)
        connections = _shared_openrouter_connections(
            [request.coordinator.model_dump(), request.specialist.model_dump()],
            previous_connections,
        )
        agent_profile_vault.save(name, {"openrouter": connections[0]["api_key"]})
    except AgentProfileStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    storage.save_agent_profile(name, connections)
    agent_connections[:] = connections
    active_agent_profile = name
    agent_profile_load_error = None
    return _public_agent_config()


@app.post("/api/agent/profiles/activate", tags=["Agents"])
def activate_agent_profile(request: AgentProfileActivateInput) -> dict[str, Any]:
    global active_agent_profile, agent_profile_load_error
    name = request.name.strip()
    profile = storage.get_agent_profile(name)
    if not profile:
        raise HTTPException(status_code=404, detail="Profil introuvable.")
    try:
        keys = agent_profile_vault.load(name)
    except AgentProfileStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if not storage.set_active_agent_profile(name):
        raise HTTPException(status_code=404, detail="Profil introuvable.")
    agent_connections[:] = _profile_connections(profile, keys)
    active_agent_profile = profile["name"]
    agent_profile_load_error = None
    return _public_agent_config()


@app.delete("/api/agent/profiles/{profile_name}", tags=["Agents"])
def delete_agent_profile(profile_name: str) -> dict[str, Any]:
    global active_agent_profile, agent_profile_load_error
    profile = storage.get_agent_profile(profile_name)
    if not profile:
        raise HTTPException(status_code=404, detail="Profil introuvable.")
    try:
        agent_profile_vault.delete(profile["name"])
    except AgentProfileStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    storage.delete_agent_profile(profile["name"])
    if active_agent_profile == profile["name"]:
        agent_connections[:] = [
            {"provider": "openrouter", "model": DEFAULT_AGENT_MODEL, "api_key": ""},
            {"provider": "openrouter", "model": DEFAULT_AGENT_MODEL, "api_key": ""},
        ]
        active_agent_profile = None
        agent_profile_load_error = None
    return _public_agent_config()


def _safe_agent_tool_arguments(arguments: Any) -> str:
    if not isinstance(arguments, dict):
        return ""
    safe_arguments: dict[str, str | int] = {}
    container_id = arguments.get("container_id")
    if isinstance(container_id, str) and 12 <= len(container_id) <= 64 and all(
        character in "0123456789abcdefABCDEF" for character in container_id
    ):
        safe_arguments["container_id"] = container_id.lower()
    tail = arguments.get("tail")
    if isinstance(tail, int) and not isinstance(tail, bool) and 1 <= tail <= 200:
        safe_arguments["tail"] = tail
    return json.dumps(safe_arguments, ensure_ascii=False) if safe_arguments else ""


def _append_agent_event(run: dict[str, Any], event: dict[str, Any]) -> None:
    safe_event: dict[str, Any] = {"at": now_utc(), "type": event.get("type", "event")}
    for key in ("agent", "status", "model", "tool", "error", "stage", "operation", "decision", "hook", "mcp_tool", "reason"):
        value = event.get(key)
        if value is not None:
            safe_event[key] = redact_secrets(str(value))[:500]
    for key in ("duration_ms", "tool_count", "call_id"):
        value = event.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            safe_event[key] = value
    if "args" in event:
        safe_arguments = _safe_agent_tool_arguments(event["args"])
        if safe_arguments:
            safe_event["args"] = safe_arguments
    run["events"].append(safe_event)
    if len(run["events"]) > 300:
        del run["events"][:-300]


async def _execute_agent_run(
    run_id: str,
    question: str,
    connections: list[dict[str, str]],
    role: str = "orchestrator",
    history: list[dict[str, str]] | None = None,
) -> None:
    run = agent_runs[run_id]
    run["status"] = "running"
    child_env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "HOME",
        }
    }
    child_env["PYTHON_EXECUTABLE"] = sys.executable
    child_env["PYTHONPATH"] = str(PROJECT_ROOT)
    payload = json.dumps({
        "question": question,
        "role": role,
        "history": history or [],
        "connections": connections,
    }, ensure_ascii=False).encode("utf-8")
    process: asyncio.subprocess.Process | None = None
    stderr_task: asyncio.Task[bytes] | None = None
    try:
        process = await asyncio.create_subprocess_exec(
            "node",
            str(PROJECT_ROOT / "agents" / "pi_agent.mjs"),
            cwd=str(PROJECT_ROOT),
            env=child_env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if process.stdin is None or process.stdout is None or process.stderr is None:
            raise RuntimeError("Impossible d’initialiser le processus Pi.")
        stderr_task = asyncio.create_task(process.stderr.read())
        process.stdin.write(payload)
        await process.stdin.drain()
        process.stdin.close()
        async with asyncio.timeout(300):
            while line := await process.stdout.readline():
                if len(line) > 65536:
                    continue
                try:
                    event = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(event, dict):
                    _append_agent_event(run, event)
                    if event.get("type") == "done":
                        run["answer"] = redact_secrets(str(event.get("answer", "")))[:20000]
                    elif event.get("type") == "failed":
                        run["error"] = redact_secrets(str(event.get("error", "L’agent Pi a rencontré une erreur.")))[:1000]
            return_code = await process.wait()
        await stderr_task
        if return_code == 0 and run.get("answer", "").strip():
            run["status"] = "completed"
        else:
            run["status"] = "failed"
            if not run.get("error"):
                run["error"] = (
                    "Pi a terminé sans réponse textuelle. Essayez un modèle compatible avec les appels d’outils."
                    if return_code == 0
                    else "Pi a échoué sans fournir de diagnostic. Consultez les événements de l’analyse et vérifiez la configuration."
                )
    except TimeoutError:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        run["status"] = "failed"
        run["error"] = "Délai maximal d’analyse Pi dépassé."
    except asyncio.CancelledError:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        raise
    except Exception:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        run["status"] = "failed"
        run["error"] = "Impossible d’exécuter Pi ou de joindre le serveur MCP. Vérifiez les dépendances."
    finally:
        if stderr_task is not None and not stderr_task.done():
            await stderr_task
        run["updated_at"] = now_utc()
        agent_tasks.pop(run_id, None)


@app.post("/api/agent/ask", tags=["Agents"])
async def ask_agents(request: AgentQuestionInput) -> dict[str, str]:
    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="La question ne peut pas être vide.")
    if contains_private_information(question) or any(
        contains_private_information(message.content) for message in request.history
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "Contenu refusé : le message ou son historique semble contenir un secret ou une donnée personnelle. "
                "Supprimez cette valeur avant de réessayer."
            ),
        )
    missing_packages = _missing_agent_node_packages()
    if missing_packages:
        raise HTTPException(
            status_code=503,
            detail=f"Dépendances Node.js manquantes ({', '.join(missing_packages)}). Exécutez npm ci.",
        )
    if not _public_agent_config()["shared_key_configured"]:
        raise HTTPException(
            status_code=409,
            detail="Configurez une seule clé API OpenRouter identique pour l’orchestrateur et le sous-agent.",
        )
    if agent_tasks:
        raise HTTPException(
            status_code=429,
            detail="Une analyse est déjà en cours. Attendez qu’elle se termine avant d’en lancer une autre.",
        )
    run_id = str(uuid4())
    history = [message.model_dump() for message in request.history]
    workflow = "direct_specialist" if request.role == "specialist" else "specialist_then_orchestrator"
    run = {
        "id": run_id,
        "status": "queued",
        "role": request.role,
        "question": question,
        "events": [{
            "at": now_utc(),
            "type": "workflow_stage",
            "stage": workflow,
            "status": "queued",
        }],
        "answer": None,
        "created_at": now_utc(),
    }
    agent_runs[run_id] = run
    agent_tasks[run_id] = asyncio.create_task(
        _execute_agent_run(
            run_id,
            question,
            [dict(item) for item in agent_connections],
            request.role,
            history,
        )
    )
    return {"run_id": run_id, "status": "queued"}


@app.get("/api/agent/runs/{run_id}", tags=["Agents"])
def get_agent_run(run_id: str) -> dict[str, Any]:
    run = agent_runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Analyse introuvable.")
    return dict(run)


@app.get("/api/stream", tags=["Événements"])
async def stream() -> StreamingResponse:
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
    subscribers.add(queue)

    async def event_stream():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            subscribers.discard(queue)

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
