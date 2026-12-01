"""Explicit, constrained Docker Hub image deployment for the local UI."""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

import docker
from docker.errors import APIError, DockerException, ImageNotFound

from app.secrets import redact_secrets

_REPOSITORY_PART = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_EXPOSED_PORT = re.compile(r"^([0-9]{1,5})/(tcp|udp)$")


class ContainerDeploymentError(Exception):
    """A safe, user-visible Docker deployment failure."""


def normalize_docker_hub_image(value: str) -> str:
    image = value.strip()
    if not image or len(image) > 255 or "@" in image:
        raise ValueError("Saisissez un nom d’image Docker Hub avec un tag facultatif.")
    if image.startswith("docker.io/"):
        image = image[len("docker.io/"):]
    elif "/" in image and ("." in image.split("/", 1)[0] or ":" in image.split("/", 1)[0]):
        raise ValueError("Seules les images hébergées sur Docker Hub sont acceptées.")

    image_name, separator, tag = image.rpartition(":")
    if not separator:
        image_name, tag = image, "latest"
    if not _TAG.fullmatch(tag):
        raise ValueError("Le tag d’image est invalide.")

    parts = image_name.split("/")
    if len(parts) == 1:
        parts.insert(0, "library")
    if len(parts) != 2 or not all(_REPOSITORY_PART.fullmatch(part) for part in parts):
        raise ValueError("Utilisez un nom Docker Hub de la forme « nginx » ou « utilisateur/image:tag ».")
    return f"docker.io/{'/'.join(parts)}:{tag}"


def _published_ports(container: Any) -> list[dict[str, str]]:
    port_bindings = container.attrs.get("NetworkSettings", {}).get("Ports", {}) or {}
    published: list[dict[str, str]] = []
    for container_port, bindings in sorted(port_bindings.items()):
        for binding in bindings or []:
            host_ip = binding.get("HostIp")
            host_port = binding.get("HostPort")
            if host_ip and host_port:
                published.append({
                    "container_port": container_port,
                    "host_ip": host_ip,
                    "host_port": str(host_port),
                })
    return published


def deploy_docker_hub_image(image_name: str) -> dict[str, Any]:
    image_reference = normalize_docker_hub_image(image_name)
    client = None
    try:
        client = docker.from_env(timeout=180)
        image = client.images.pull(image_reference)
        image.reload()

        exposed_ports = image.attrs.get("Config", {}).get("ExposedPorts", {}) or {}
        bindings: dict[str, tuple[str, None]] = {}
        for port_spec in exposed_ports:
            match = _EXPOSED_PORT.fullmatch(port_spec) if isinstance(port_spec, str) else None
            if match and 1 <= int(match.group(1)) <= 65535:
                bindings[port_spec] = ("127.0.0.1", None)

        repository = image_reference.removeprefix("docker.io/").rsplit(":", 1)[0]
        generated_name = f"dockwatch-{repository.replace('/', '-')}-{uuid4().hex[:8]}"
        container = client.containers.run(
            image.id,
            name=generated_name,
            detach=True,
            ports=bindings or None,
            mem_limit="512m",
            memswap_limit="512m",
            nano_cpus=1_000_000_000,
            labels={"com.dockwatch.managed": "true"},
        )
        container.reload()
        return {
            "id": container.short_id,
            "name": container.name,
            "image": image_reference,
            "status": container.status,
            "ports": _published_ports(container),
            "limits": {"memory": "512m", "cpus": 1},
        }
    except ImageNotFound as error:
        raise ContainerDeploymentError("Image introuvable sur Docker Hub. Vérifiez le nom et le tag.") from error
    except APIError as error:
        explanation = getattr(error, "explanation", None) or str(error)
        detail = redact_secrets(str(explanation)).strip()[:500]
        raise ContainerDeploymentError(f"Le daemon Docker a refusé le déploiement : {detail}") from error
    except DockerException as error:
        detail = redact_secrets(str(error)).strip()[:500]
        raise ContainerDeploymentError(f"Impossible de joindre Docker ou de télécharger l’image : {detail}") from error
    finally:
        if client is not None:
            client.close()
