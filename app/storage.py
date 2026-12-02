"""Dépôt SQLite idempotent pour l'historique, les incidents et les démos.

Une connexion courte par opération évite de partager un handle SQLite entre la
boucle asynchrone et les threads FastAPI. Les données structurées sont JSON.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Storage:
    def __init__(self, path: Path, retention_days: int = 14) -> None:
        self.path = path
        self.retention_days = max(1, retention_days)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            if self.path.parent.resolve() != Path.cwd().resolve():
                os.chmod(self.path.parent, 0o700)
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                os.chmod(self.path, 0o600)
            else:
                os.close(descriptor)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS containers_snapshot (
                    container_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    container_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_container_time
                    ON events(container_id, occurred_at);
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    container_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detected_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_incidents_detected
                    ON incidents(detected_at DESC);
                CREATE TABLE IF NOT EXISTS analyses (
                    id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
                    generated_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_analyses_incident_time
                    ON analyses(incident_id, generated_at DESC);
                CREATE TABLE IF NOT EXISTS demo_runs (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_profiles (
                    name TEXT PRIMARY KEY,
                    coordinator_provider TEXT NOT NULL,
                    coordinator_model TEXT NOT NULL,
                    coordinator_key_configured INTEGER NOT NULL,
                    specialist_provider TEXT NOT NULL,
                    specialist_model TEXT NOT NULL,
                    specialist_key_configured INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                """
            )
            cutoff = (datetime.now(timezone.utc) - timedelta(days=self.retention_days)).isoformat()
            db.execute("DELETE FROM incidents WHERE detected_at < ?", (cutoff,))
            db.execute("DELETE FROM events WHERE occurred_at < ?", (cutoff,))

    def save_agent_profile(self, name: str, connections: list[dict[str, Any]]) -> None:
        updated_at = utc_now()
        coordinator, specialist = connections
        with self._connect() as db:
            db.execute("UPDATE agent_profiles SET active=0")
            db.execute(
                """INSERT INTO agent_profiles(
                       name, coordinator_provider, coordinator_model, coordinator_key_configured,
                       specialist_provider, specialist_model, specialist_key_configured, active, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(name) DO UPDATE SET
                       coordinator_provider=excluded.coordinator_provider,
                       coordinator_model=excluded.coordinator_model,
                       coordinator_key_configured=excluded.coordinator_key_configured,
                       specialist_provider=excluded.specialist_provider,
                       specialist_model=excluded.specialist_model,
                       specialist_key_configured=excluded.specialist_key_configured,
                       active=1,
                       updated_at=excluded.updated_at""",
                (
                    name,
                    coordinator["provider"],
                    coordinator["model"],
                    int(bool(coordinator["api_key"])),
                    specialist["provider"],
                    specialist["model"],
                    int(bool(specialist["api_key"])),
                    updated_at,
                ),
            )

    def list_agent_profiles(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT name, coordinator_provider, coordinator_model, coordinator_key_configured,
                          specialist_provider, specialist_model, specialist_key_configured, active, updated_at
                   FROM agent_profiles ORDER BY name COLLATE NOCASE"""
            ).fetchall()
        return [self._agent_profile_from_row(row) for row in rows]

    def get_agent_profile(self, name: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(
                """SELECT name, coordinator_provider, coordinator_model, coordinator_key_configured,
                          specialist_provider, specialist_model, specialist_key_configured, active, updated_at
                   FROM agent_profiles WHERE name=?""",
                (name,),
            ).fetchone()
        return self._agent_profile_from_row(row) if row else None

    def get_active_agent_profile(self) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(
                """SELECT name, coordinator_provider, coordinator_model, coordinator_key_configured,
                          specialist_provider, specialist_model, specialist_key_configured, active, updated_at
                   FROM agent_profiles WHERE active=1 LIMIT 1"""
            ).fetchone()
        return self._agent_profile_from_row(row) if row else None

    def set_active_agent_profile(self, name: str) -> bool:
        with self._connect() as db:
            row = db.execute("SELECT 1 FROM agent_profiles WHERE name=?", (name,)).fetchone()
            if not row:
                return False
            db.execute("UPDATE agent_profiles SET active=0")
            db.execute("UPDATE agent_profiles SET active=1 WHERE name=?", (name,))
        return True

    def delete_agent_profile(self, name: str) -> bool:
        with self._connect() as db:
            cursor = db.execute("DELETE FROM agent_profiles WHERE name=?", (name,))
        return cursor.rowcount > 0

    @staticmethod
    def _agent_profile_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "name": row["name"],
            "coordinator": {
                "provider": row["coordinator_provider"],
                "model": row["coordinator_model"],
                "key_configured": bool(row["coordinator_key_configured"]),
            },
            "specialist": {
                "provider": row["specialist_provider"],
                "model": row["specialist_model"],
                "key_configured": bool(row["specialist_key_configured"]),
            },
            "active": bool(row["active"]),
            "updated_at": row["updated_at"],
        }

    def save_snapshot(self, containers: list[dict[str, Any]], observed_at: str) -> dict[str, dict[str, Any]]:
        """Persist latest states and return the previously persisted snapshot."""
        with self._connect() as db:
            rows = db.execute("SELECT container_id, payload FROM containers_snapshot").fetchall()
            previous = {row["container_id"]: json.loads(row["payload"]) for row in rows}
            db.executemany(
                """INSERT INTO containers_snapshot(container_id, payload, observed_at)
                   VALUES (?, ?, ?) ON CONFLICT(container_id) DO UPDATE SET
                   payload=excluded.payload, observed_at=excluded.observed_at""",
                [
                    (str(item["id"]), json.dumps(item, ensure_ascii=False), observed_at)
                    for item in containers if item.get("id")
                ],
            )
            # Replace the snapshot set so an expected container can later be
            # recognized as missing. Stopped containers remain present because
            # the monitor requests all containers.
            current_ids = [str(item["id"]) for item in containers if item.get("id")]
            if current_ids:
                placeholders = ",".join("?" for _ in current_ids)
                db.execute(f"DELETE FROM containers_snapshot WHERE container_id NOT IN ({placeholders})", current_ids)
            else:
                db.execute("DELETE FROM containers_snapshot")
        return previous

    def save_event(self, event: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO events(id, container_id, event_type, occurred_at, payload) VALUES (?, ?, ?, ?, ?)",
                (event["id"], event["container_id"], event["event_type"], event["occurred_at"], json.dumps(event, ensure_ascii=False)),
            )

    def create_incident(self, incident: dict[str, Any], dedup_seconds: int = 30) -> tuple[dict[str, Any], bool]:
        """Insert once per container/type within the deduplication window."""
        detected = datetime.fromisoformat(incident["detected_at"])
        cutoff = (detected - timedelta(seconds=max(1, dedup_seconds))).isoformat()
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM incidents WHERE container_id=? AND event_type=? AND detected_at>=? ORDER BY detected_at DESC LIMIT 1",
                (incident["container_id"], incident["event_type"], cutoff),
            ).fetchone()
            if row:
                return json.loads(row["payload"]), False
            payload = dict(incident)
            payload.setdefault("status", "nouveau")
            db.execute(
                "INSERT INTO incidents(id, container_id, event_type, detected_at, status, payload) VALUES (?, ?, ?, ?, ?, ?)",
                (payload["id"], payload["container_id"], payload["event_type"], payload["detected_at"], payload["status"], json.dumps(payload, ensure_ascii=False)),
            )
        return payload, True

    def update_incident(self, incident_id: str, **changes: Any) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM incidents WHERE id=?", (incident_id,)).fetchone()
            if not row:
                return None
            payload = json.loads(row["payload"])
            payload.update(changes)
            db.execute(
                "UPDATE incidents SET status=?, payload=? WHERE id=?",
                (payload.get("status", "nouveau"), json.dumps(payload, ensure_ascii=False), incident_id),
            )
        return payload

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM incidents WHERE id=?", (incident_id,)).fetchone()
            return json.loads(row["payload"]) if row else None

    def list_incidents(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM incidents ORDER BY detected_at DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
            return [json.loads(row["payload"]) for row in rows]

    def events_for(self, container_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM events WHERE container_id=? ORDER BY occurred_at DESC LIMIT ?", (container_id, max(1, min(limit, 200)))).fetchall()
            return [json.loads(row["payload"]) for row in reversed(rows)]

    def save_analysis(self, incident_id: str, analysis: dict[str, Any], status: str = "analysé") -> None:
        analysis_id = f"{incident_id}:{analysis.get('generated_at', utc_now())}"
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO analyses(id, incident_id, generated_at, status, payload) VALUES (?, ?, ?, ?, ?)",
                (analysis_id, incident_id, analysis.get("generated_at", utc_now()), status, json.dumps(analysis, ensure_ascii=False)),
            )
            incident_row = db.execute("SELECT payload FROM incidents WHERE id=?", (incident_id,)).fetchone()
            if incident_row:
                payload = json.loads(incident_row["payload"])
                payload["analysis"] = analysis
                payload["status"] = status
                db.execute("UPDATE incidents SET status=?, payload=? WHERE id=?", (status, json.dumps(payload, ensure_ascii=False), incident_id))

    def save_demo_run(self, run: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO demo_runs(id, created_at, status, payload) VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, payload=excluded.payload",
                (run["id"], run["created_at"], run["status"], json.dumps(run, ensure_ascii=False)),
            )

    def get_demo_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM demo_runs WHERE id=?", (run_id,)).fetchone()
            return json.loads(row["payload"]) if row else None

    def attach_incident_to_demo_run(self, incident: dict[str, Any]) -> dict[str, Any] | None:
        """Match an observed stop to its outstanding explicitly requested demo."""
        with self._connect() as db:
            rows = db.execute("SELECT id, payload FROM demo_runs WHERE status='stop_requested'").fetchall()
            for row in rows:
                run = json.loads(row["payload"])
                if run.get("container_id") != incident.get("container_id"):
                    continue
                run["incident_id"] = incident["id"]
                run["status"] = "stopped"
                run.setdefault("steps", []).append(
                    {"at": incident["detected_at"], "step": "transition_detected", "evidence": "inventory_reconciliation"}
                )
                db.execute(
                    "UPDATE demo_runs SET status=?, payload=? WHERE id=?",
                    (run["status"], json.dumps(run, ensure_ascii=False), row["id"]),
                )
                return run
        return None
