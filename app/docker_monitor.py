"""Collecte périodique en lecture seule de l’inventaire Docker local."""

import asyncio
from datetime import datetime, timezone
from typing import Any

import docker


class DockerMonitor:
    def __init__(self, poll_interval_seconds: int = 5) -> None:
        self.poll_interval_seconds = max(1, poll_interval_seconds)
        self.containers: list[dict[str, Any]] = []
        self.connected = False
        self.last_checked_at: str | None = None
        self.error: str | None = None
        self._client = None

    def _read_inventory(self) -> list[dict[str, Any]]:
        if self._client is None:
            self._client = docker.from_env(timeout=5)

        found: list[dict[str, object]] = []
        for container in self._client.containers.list(all=True):
            attrs = container.attrs
            state = attrs.get("State", {})
            config = attrs.get("Config", {})
            networks = attrs.get("NetworkSettings", {}).get("Networks", {})
            found.append(
                {
                    "id": container.short_id,
                    "name": container.name,
                    "image": config.get("Image", "Image inconnue"),
                    "status": container.status,
                    "state": state.get("Status", container.status),
                    "created": attrs.get("Created", "Inconnue"),
                    "started_at": state.get("StartedAt", "Inconnue"),
                    "finished_at": state.get("FinishedAt", "Inconnue"),
                    "exit_code": state.get("ExitCode"),
                    "container_error": state.get("Error", ""),
                    "oom_killed": state.get("OOMKilled", False),
                    "networks": sorted(networks.keys()),
                }
            )
        return found

    async def refresh(self) -> None:
        try:
            new_inventory = await asyncio.to_thread(self._read_inventory)
            self.containers = new_inventory
            self.connected = True
            self.error = None
        except Exception as exc:
            # Docker indisponible ne doit pas arrêter l'API ni l'écran de santé.
            self.connected = False
            self.error = str(exc) or "Connexion au moteur Docker impossible."
        finally:
            self.last_checked_at = datetime.now(timezone.utc).isoformat()

    async def run(self) -> None:
        while True:
            await self.refresh()
            await asyncio.sleep(self.poll_interval_seconds)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

