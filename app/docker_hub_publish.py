"""Build and publish user-supplied projects to Docker Hub."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

import yaml

from app.secrets import redact_secrets

_NAME_PART = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
_MAX_EXTRACTED_BYTES = 200 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 2000
_MAX_ENTRY_BYTES = 50 * 1024 * 1024
_MAX_COMPOSE_BYTES = 2 * 1024 * 1024
_COMMAND_TIMEOUT_SECONDS = 30 * 60
_DOCKER_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_TLS",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
)
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class DockerHubPublishError(Exception):
    """A safe, user-visible Docker Hub publication failure."""


def validate_publish_target(
    username: str,
    namespace: str,
    repository: str,
    tag: str,
) -> tuple[str, str, str, str]:
    account = username.strip()
    owner = namespace.strip().lower()
    repo = repository.strip().lower()
    image_tag = tag.strip()

    if not account or len(account) > 128 or not _NAME_PART.fullmatch(account.lower()):
        raise ValueError("Le nom de compte Docker Hub est invalide.")
    if not _NAME_PART.fullmatch(owner):
        raise ValueError("Le compte ou l’organisation de destination Docker Hub est invalide.")
    if not _NAME_PART.fullmatch(repo):
        raise ValueError("Le nom du dépôt doit contenir uniquement des lettres minuscules, chiffres, points, tirets ou soulignés.")
    if not _TAG.fullmatch(image_tag):
        raise ValueError("Le tag d’image est invalide.")
    if len(f"{owner}/{repo}:{image_tag}") > 255:
        raise ValueError("La référence Docker Hub complète dépasse la longueur maximale.")
    return account, owner, repo, image_tag


def _image_reference(namespace: str, repository: str, tag: str) -> str:
    return f"docker.io/{namespace}/{repository}:{tag}"


def _path_is_within(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _archive_target(root: Path, name: str) -> Path:
    if (
        not name
        or "\\" in name
        or "\x00" in name
        or ":" in name
        or name.startswith("/")
        or PureWindowsPath(name).is_absolute()
    ):
        raise ValueError("L’archive contient un chemin de fichier interdit.")
    parts = PurePosixPath(name).parts
    if not parts or any(part in {"", ".", ".."} or part.endswith((" ", ".")) for part in parts):
        raise ValueError("L’archive contient un chemin de fichier interdit.")
    if any(part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES for part in parts):
        raise ValueError("L’archive contient un nom de fichier interdit sur Windows.")
    target = root.joinpath(*parts)
    if not _path_is_within(root, target):
        raise ValueError("L’archive tente de sortir de son dossier temporaire.")
    return target


def _extract_project_archive(archive_bytes: bytes, destination: Path) -> Path:
    if not archive_bytes or len(archive_bytes) > _MAX_ARCHIVE_BYTES:
        raise ValueError("L’archive ZIP est vide ou dépasse la limite de 50 Mo.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except (zipfile.BadZipFile, OSError) as error:
        raise ValueError("Le fichier fourni n’est pas une archive ZIP valide.") from error

    with archive:
        entries = archive.infolist()
        if not entries or len(entries) > _MAX_ARCHIVE_ENTRIES:
            raise ValueError("L’archive ZIP est vide ou contient trop de fichiers.")

        seen: set[str] = set()
        total_size = 0
        for info in entries:
            target = _archive_target(destination, info.filename)
            normalized_name = str(target.relative_to(destination)).casefold()
            if normalized_name in seen:
                raise ValueError("L’archive ZIP contient des chemins de fichiers en double.")
            seen.add(normalized_name)

            mode = (info.external_attr >> 16) & 0xFFFF
            file_type = stat.S_IFMT(mode)
            if file_type == stat.S_IFLNK or (file_type and file_type not in {stat.S_IFREG, stat.S_IFDIR}):
                raise ValueError("Les liens symboliques et fichiers spéciaux sont interdits dans l’archive.")
            if info.flag_bits & 0x1:
                raise ValueError("Les archives ZIP chiffrées ne sont pas prises en charge.")
            if info.file_size < 0 or info.file_size > _MAX_ENTRY_BYTES:
                raise ValueError("Un fichier de l’archive dépasse la limite de 50 Mo.")
            total_size += info.file_size
            if total_size > _MAX_EXTRACTED_BYTES:
                raise ValueError("Le contenu décompressé dépasse la limite de 200 Mo.")
            if info.file_size > 1024 * 1024 and info.file_size > max(1, info.compress_size) * 200:
                raise ValueError("Le taux de compression de l’archive est anormalement élevé.")

            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with archive.open(info) as source, target.open("xb") as output:
                    copied = 0
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        copied += len(chunk)
                        if copied > info.file_size:
                            raise ValueError("Un fichier ZIP dépasse la taille déclarée dans l’archive.")
                        output.write(chunk)
                    if copied != info.file_size:
                        raise ValueError("Un fichier ZIP est incomplet.")
            except (OSError, RuntimeError, zipfile.BadZipFile) as error:
                raise ValueError("Impossible d’extraire un fichier de l’archive ZIP.") from error

    children = list(destination.iterdir())
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    return destination


def _relative_project_path(root: Path, value: str, label: str) -> Path:
    normalized = value.strip().replace("\\", "/")
    relative = PurePosixPath(normalized)
    if (
        not normalized
        or "\x00" in normalized
        or ":" in normalized
        or relative.is_absolute()
        or PureWindowsPath(value).is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise ValueError(f"Le chemin {label} doit rester relatif à l’archive du projet.")
    candidate = root.joinpath(*relative.parts)
    if not _path_is_within(root, candidate):
        raise ValueError(f"Le chemin {label} sort du dossier du projet.")
    if not candidate.is_file():
        raise ValueError(f"Le fichier {label} « {normalized} » est introuvable dans l’archive.")
    return candidate


def _compose_local_path(root: Path, base: Path, value: str, label: str, *, must_exist: bool) -> Path:
    if not value or "\x00" in value or ":" in value or "://" in value:
        raise ValueError(f"Le chemin {label} doit être local et relatif à l’archive.")
    relative = PurePosixPath(value.replace("\\", "/"))
    if relative.is_absolute() or PureWindowsPath(value).is_absolute():
        raise ValueError(f"Le chemin {label} doit rester dans l’archive du projet.")
    candidate = (base / Path(*relative.parts)).resolve()
    if not _path_is_within(root, candidate):
        raise ValueError(f"Le chemin {label} sort du dossier du projet.")
    if must_exist and not candidate.is_file() and not candidate.is_dir():
        raise ValueError(f"Le chemin {label} « {value} » est introuvable dans l’archive.")
    return candidate


def _validate_compose_source(compose_path: Path, root: Path) -> dict[str, Any]:
    if compose_path.stat().st_size > _MAX_COMPOSE_BYTES:
        raise ValueError("Le fichier Compose dépasse la limite de 2 Mo.")
    try:
        source = yaml.safe_load(compose_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, RecursionError, yaml.YAMLError) as error:
        raise ValueError("Le fichier Compose est illisible ou invalide.") from error
    if not isinstance(source, dict) or not isinstance(source.get("services"), dict):
        raise ValueError("Le fichier Compose doit définir un objet « services ».")
    if any(key in source for key in ("include", "secrets", "configs")):
        raise ValueError("Les sections Compose include, secrets et configs ne sont pas prises en charge pour cette publication.")

    build_count = 0
    for service_name, service in source["services"].items():
        if not isinstance(service_name, str) or not isinstance(service, dict):
            raise ValueError("La section Compose services contient une entrée invalide.")
        if any(key in service for key in ("env_file", "extends", "secrets", "configs")):
            raise ValueError(f"Le service « {service_name} » utilise un fichier ou une extension externe non pris en charge.")
        build = service.get("build")
        if build is None:
            continue
        build_count += 1
        if isinstance(build, str):
            build_options: dict[str, Any] = {"context": build}
        elif isinstance(build, dict):
            build_options = build
        else:
            raise ValueError(f"La configuration build du service « {service_name} » est invalide.")
        if any(key in build_options for key in ("additional_contexts", "secrets", "ssh", "entitlements")):
            raise ValueError(f"Le service « {service_name} » demande des contextes, secrets ou accès de build non pris en charge.")
        if build_options.get("privileged") is True:
            raise ValueError(f"Le build privilégié du service « {service_name} » est interdit.")
        network = build_options.get("network")
        if network not in (None, "default", "none"):
            raise ValueError(f"Le réseau de build du service « {service_name} » n’est pas autorisé.")

        context = build_options.get("context", ".")
        if not isinstance(context, str):
            raise ValueError(f"Le contexte du service « {service_name} » doit être un chemin local.")
        context_path = _compose_local_path(root, compose_path.parent, context, "build context", must_exist=True)
        if not context_path.is_dir():
            raise ValueError(f"Le contexte du service « {service_name} » doit désigner un dossier.")
        inline_dockerfile = build_options.get("dockerfile_inline")
        dockerfile = build_options.get("dockerfile", "Dockerfile")
        if inline_dockerfile is None:
            if not isinstance(dockerfile, str):
                raise ValueError(f"Le Dockerfile du service « {service_name} » est invalide.")
            _compose_local_path(root, context_path, dockerfile, "Dockerfile", must_exist=True)
        elif not isinstance(inline_dockerfile, str):
            raise ValueError(f"Le Dockerfile intégré du service « {service_name} » est invalide.")

    if build_count == 0:
        raise ValueError("Aucun service Compose ne contient de configuration build.")
    return source


def _safe_detail(output: str, access_token: str) -> str:
    detail = redact_secrets(output)
    if access_token:
        detail = detail.replace(access_token, "[masqué]")
    lines = [line.strip() for line in detail.splitlines() if line.strip()]
    return " ".join(lines)[-600:]


def _docker_environment(config_directory: Path) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in _DOCKER_ENV_KEYS and value
    }
    environment["DOCKER_CONFIG"] = str(config_directory)
    return environment


def _run_docker_command(
    command: list[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    access_token: str,
    operation: str,
    stdin: str | None = None,
) -> None:
    try:
        with tempfile.TemporaryFile(mode="w+b") as output:
            completed = subprocess.run(
                command,
                cwd=cwd,
                env=environment,
                input=stdin.encode("utf-8") if stdin is not None else None,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=_COMMAND_TIMEOUT_SECONDS,
                check=False,
            )
            if completed.returncode == 0:
                return
            output.seek(0, os.SEEK_END)
            output.seek(max(0, output.tell() - 8192))
            detail = _safe_detail(output.read().decode("utf-8", errors="replace"), access_token)
    except subprocess.TimeoutExpired as error:
        raise DockerHubPublishError(f"La commande Docker « {operation} » a dépassé la limite de 30 minutes.") from error
    except OSError as error:
        raise DockerHubPublishError(f"Impossible d’exécuter la commande Docker « {operation} ».") from error

    if operation == "login":
        raise DockerHubPublishError("Connexion Docker Hub refusée. Vérifiez le compte et le jeton d’accès.")
    suffix = f" Détail : {detail}" if detail else ""
    raise DockerHubPublishError(f"La commande Docker « {operation} » a échoué (code {completed.returncode}).{suffix}")


def _compose_configuration(
    docker: str,
    compose_path: Path,
    project_root: Path,
    temporary_root: Path,
    environment: dict[str, str],
    namespace: str,
    repository: str,
    tag: str,
    access_token: str,
) -> tuple[Path, list[str]]:
    source = _validate_compose_source(compose_path, project_root)
    try:
        completed = subprocess.run(
            [docker, "compose", "-f", str(compose_path), "config", "--format", "json"],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise DockerHubPublishError("La validation du fichier Compose a dépassé 2 minutes.") from error
    except OSError as error:
        raise DockerHubPublishError("Impossible de valider le fichier avec Docker Compose v2.") from error
    if completed.returncode != 0:
        detail = _safe_detail(completed.stderr, access_token)
        suffix = f" Détail : {detail}" if detail else ""
        raise DockerHubPublishError(f"Docker Compose a refusé le fichier fourni.{suffix}")
    if len(completed.stdout) > 8 * 1024 * 1024:
        raise ValueError("La configuration Compose résolue est trop volumineuse.")
    try:
        configuration = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise DockerHubPublishError("Docker Compose a renvoyé une configuration invalide.") from error
    if not isinstance(configuration, dict):
        raise DockerHubPublishError("Docker Compose a renvoyé une configuration invalide.")

    configured_services = configuration.get("services")
    if not isinstance(configured_services, dict):
        raise ValueError("La configuration Compose résolue ne contient aucun service.")

    publish_services: dict[str, Any] = {}
    image_references: list[str] = []
    image_names: set[str] = set()
    for service_name, service in configured_services.items():
        if not isinstance(service, dict) or not service.get("build"):
            continue
        raw_service = source["services"].get(service_name)
        raw_build = raw_service.get("build") if isinstance(raw_service, dict) else None
        build = raw_build if isinstance(raw_build, dict) else {"context": raw_build or "."}
        resolved_build = service["build"] if isinstance(service.get("build"), dict) else {"context": service["build"]}
        context = resolved_build.get("context", str(project_root))
        if not isinstance(context, str):
            raise ValueError(f"Le contexte résolu du service « {service_name} » est invalide.")
        context_path = Path(context)
        if not context_path.is_absolute():
            context_path = project_root / context_path
        if not _path_is_within(project_root, context_path):
            raise ValueError(f"Le contexte résolu du service « {service_name} » sort du dossier du projet.")
        dockerfile = resolved_build.get("dockerfile")
        if dockerfile:
            dockerfile_path = Path(dockerfile)
            if not dockerfile_path.is_absolute():
                dockerfile_path = context_path / dockerfile_path
            if not _path_is_within(project_root, dockerfile_path):
                raise ValueError(f"Le Dockerfile résolu du service « {service_name} » sort du dossier du projet.")
        if build.get("dockerfile_inline") is not None and not resolved_build.get("dockerfile_inline"):
            raise ValueError(f"Le Dockerfile intégré du service « {service_name} » n’a pas été conservé par Compose.")

        suffix = re.sub(r"[^a-z0-9]+", "-", service_name.lower()).strip("-")
        if not suffix:
            raise ValueError(f"Le nom de service « {service_name} » ne peut pas devenir un nom d’image.")
        image_name = f"{repository}-{suffix}"
        if (
            len(image_name) > 255
            or len(f"{namespace}/{image_name}:{tag}") > 255
            or not _NAME_PART.fullmatch(image_name)
        ):
            raise ValueError(f"Le nom d’image généré pour le service « {service_name} » est invalide.")
        if image_name in image_names:
            raise ValueError("Deux services Compose produisent le même nom d’image.")
        image_names.add(image_name)
        image = _image_reference(namespace, image_name, tag)
        service["image"] = image
        service.pop("depends_on", None)
        publish_services[service_name] = service
        image_references.append(image)

    if not publish_services:
        raise ValueError("Aucun service Compose ne peut être publié.")
    configuration["services"] = publish_services
    project_name = re.sub(r"[^a-z0-9]+", "-", f"dockwatch-{repository}").strip("-")
    configuration["name"] = project_name

    normalized_compose = temporary_root / "dockwatch-compose.json"
    normalized_compose.write_text(json.dumps(configuration), encoding="utf-8")
    return normalized_compose, image_references


def publish_docker_hub_project(
    archive_bytes: bytes,
    *,
    build_mode: Literal["dockerfile", "compose"],
    dockerfile_path: str,
    compose_path: str,
    username: str,
    namespace: str,
    repository: str,
    tag: str,
    access_token: str,
) -> dict[str, Any]:
    account, owner, repo, image_tag = validate_publish_target(username, namespace, repository, tag)
    token = access_token.strip()
    if not token or len(token) > 1000 or any(character.isspace() for character in token):
        raise ValueError("Saisissez un jeton d’accès Docker Hub valide.")
    if build_mode not in {"dockerfile", "compose"}:
        raise ValueError("Choisissez une méthode de build prise en charge.")
    if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
        raise ValueError("L’archive ZIP dépasse la limite de 50 Mo.")
    docker = shutil.which("docker")
    if not docker:
        raise DockerHubPublishError("Docker CLI est introuvable. Installez Docker Desktop avec Compose v2.")

    with tempfile.TemporaryDirectory(prefix="dockwatch-publish-") as temporary_directory:
        temporary_root = Path(temporary_directory)
        source_root = temporary_root / "project"
        source_root.mkdir()
        project_root = _extract_project_archive(archive_bytes, source_root)
        docker_config = temporary_root / "docker-config"
        docker_config.mkdir()
        environment = _docker_environment(docker_config)

        if build_mode == "dockerfile":
            dockerfile = _relative_project_path(project_root, dockerfile_path, "Dockerfile")
            images = [_image_reference(owner, repo, image_tag)]
        else:
            compose_file = _relative_project_path(project_root, compose_path, "Compose")
            normalized_compose, images = _compose_configuration(
                docker,
                compose_file,
                project_root,
                temporary_root,
                environment,
                owner,
                repo,
                image_tag,
                token,
            )

        _run_docker_command(
            [docker, "login", "--username", account, "--password-stdin"],
            cwd=project_root,
            environment=environment,
            access_token=token,
            operation="login",
            stdin=token,
        )
        if build_mode == "dockerfile":
            _run_docker_command(
                [docker, "build", "--file", str(dockerfile), "--tag", images[0], str(project_root)],
                cwd=project_root,
                environment=environment,
                access_token=token,
                operation="build",
            )
            _run_docker_command(
                [docker, "push", images[0]],
                cwd=project_root,
                environment=environment,
                access_token=token,
                operation="push",
            )
        else:
            project_name = re.sub(r"[^a-z0-9]+", "-", f"dockwatch-{repo}").strip("-")
            compose_args = [docker, "compose", "-f", str(normalized_compose), "--project-name", project_name, "--profile", "*"]
            _run_docker_command(
                [*compose_args, "build"],
                cwd=project_root,
                environment=environment,
                access_token=token,
                operation="compose build",
            )
            _run_docker_command(
                [*compose_args, "push"],
                cwd=project_root,
                environment=environment,
                access_token=token,
                operation="compose push",
            )

        return {"status": "published", "build_mode": build_mode, "images": images}
