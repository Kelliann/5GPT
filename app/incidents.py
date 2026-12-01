"""Transitions d'état et déduplication des incidents.

Décision: en l'absence d'écoute des événements Docker dans le collecteur actuel,
la détection est dérivée de snapshots successifs. Une première observation sert
de référence; elle ne crée pas d'incident rétroactif.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4
from typing import Any

from app.storage import Storage


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class IncidentEngine:
    def __init__(self, storage: Storage, dedup_seconds: int = 30, expected_container_ids: frozenset[str] = frozenset()) -> None:
        self.storage = storage
        self.dedup_seconds = max(1, dedup_seconds)
        self.expected_container_ids = expected_container_ids

    def observe(self, containers: list[dict[str, Any]], observed_at: str) -> list[dict[str, Any]]:
        previous = self.storage.save_snapshot(containers, observed_at)
        emitted: list[dict[str, Any]] = []
        for container in containers:
            container_id = str(container.get("id", ""))
            if not container_id:
                continue
            old = previous.get(container_id)
            current_state = str(container.get("state") or container.get("status") or "unknown").lower()
            previous_state = str((old or {}).get("state") or (old or {}).get("status") or "unknown").lower()
            if old is None or current_state == previous_state:
                continue
            event_type: str | None = None
            if previous_state == "running" and current_state in {"exited", "dead"}:
                event_type = "container_stopped" if current_state == "exited" else "container_crashed"
            event = {
                "id": str(uuid4()),
                "container_id": container_id,
                "event_type": event_type or "container_state_changed",
                "occurred_at": observed_at,
                "previous_state": previous_state,
                "current_state": current_state,
                "source": "inventory_reconciliation",
            }
            self.storage.save_event(event)
            emitted.append({"type": "event", "data": event})
            if event_type:
                incident = {
                    "id": str(uuid4()),
                    "host_id": "local",
                    "container_id": container_id,
                    "container_name": str(container.get("name", "Unknown")),
                    "image": str(container.get("image", "Unknown")),
                    "detected_at": observed_at,
                    "event_type": event_type,
                    "previous_state": previous_state,
                    "current_state": current_state,
                    "exit_code": container.get("exit_code"),
                    "container_error": str(container.get("container_error", "")),
                    "oom_killed": bool(container.get("oom_killed", False)),
                    "finished_at": str(container.get("finished_at", "")),
                    "evidence": ["inventory_reconciliation:state_transition"],
                    "log_excerpt": "",
                }
                incident, created = self.storage.create_incident(incident, self.dedup_seconds)
                if created:
                    emitted.append({"type": "incident", "data": incident})
        current_ids = {str(item.get("id", "")) for item in containers}
        for missing_id, old in previous.items():
            if missing_id in current_ids:
                continue
            expected_full_id = next(
                (full_id for full_id in self.expected_container_ids if full_id.startswith(missing_id)),
                None,
            )
            if expected_full_id is None:
                continue
            event = {
                "id": str(uuid4()),
                "container_id": expected_full_id,
                "event_type": "container_disappeared",
                "occurred_at": observed_at,
                "previous_state": str(old.get("state", "unknown")),
                "current_state": "missing",
                "source": "inventory_reconciliation",
            }
            self.storage.save_event(event)
            emitted.append({"type": "event", "data": event})
            incident = {
                "id": str(uuid4()),
                "host_id": "local",
                "container_id": expected_full_id,
                "container_name": str(old.get("name", "Unknown")),
                "image": str(old.get("image", "Unknown")),
                "detected_at": observed_at,
                "event_type": "container_disappeared",
                "previous_state": str(old.get("state", "unknown")),
                "current_state": "missing",
                "exit_code": None,
                "container_error": "",
                "oom_killed": False,
                "evidence": ["inventory_reconciliation:expected_container_missing"],
                "log_excerpt": "",
            }
            incident, created = self.storage.create_incident(incident, self.dedup_seconds)
            if created:
                emitted.append({"type": "incident", "data": incident})
        return emitted
