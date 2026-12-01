"""Safe, best-effort Discord notifications for newly detected incidents."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from app.secrets import redact_secrets

logger = logging.getLogger(__name__)
_WEBHOOK_PATH = re.compile(r"/api(?:/v\d+)?/webhooks/\d+/[A-Za-z0-9._-]+")


def validate_webhook_url(url: str) -> bool:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "discord.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or not _WEBHOOK_PATH.fullmatch(parsed.path)
    ):
        raise ValueError("DISCORD_WEBHOOK_URL must be a Discord webhook URL.")
    return True


def _safe_text(value: Any, limit: int = 1024) -> str:
    text = " ".join(str(value or "").split())
    return redact_secrets(text)[:limit] or "Non renseigné"


def build_incident_payload(incident: dict[str, Any]) -> dict[str, Any]:
    fields = [
        {
            "name": "Transition",
            "value": f"`{_safe_text(incident.get('previous_state'), 80)}` → `{_safe_text(incident.get('current_state'), 80)}`",
            "inline": True,
        },
        {
            "name": "Événement",
            "value": _safe_text(incident.get("event_type"), 100),
            "inline": True,
        },
    ]
    exit_code = incident.get("exit_code")
    if exit_code is not None:
        fields.append({"name": "Code de sortie", "value": str(exit_code)[:32], "inline": True})
    if incident.get("oom_killed"):
        fields.append({"name": "Mémoire", "value": "Arrêt OOM détecté", "inline": True})

    return {
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": "Incident Docker détecté",
                "description": f"Le conteneur **{_safe_text(incident.get('container_name'), 200)}** nécessite une vérification.",
                "color": 0xD97706,
                "fields": fields,
                "timestamp": incident.get("detected_at") or datetime.now(timezone.utc).isoformat(),
            }
        ],
    }


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


class DiscordWebhookNotifier:
    def __init__(self, webhook_url: str = "") -> None:
        self._url = webhook_url.strip()
        self._configuration_error = False
        if self._url:
            try:
                validate_webhook_url(self._url)
            except ValueError:
                self._configuration_error = True
        self._last_status = "not_sent"
        self._last_notification_at: str | None = None
        self._last_error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._url) and not self._configuration_error

    def health(self) -> dict[str, Any]:
        if not self._url:
            status = "disabled"
        elif self._configuration_error:
            status = "invalid_configuration"
        else:
            status = "ready"
        return {
            "status": status,
            "last_delivery": self._last_status,
            "last_notification_at": self._last_notification_at,
            "last_error": self._last_error,
        }

    async def notify_incident(self, incident: dict[str, Any]) -> None:
        if not self._url or self._configuration_error:
            return

        payload = build_incident_payload(incident)
        try:
            await asyncio.to_thread(self._send, payload)
        except urllib.error.HTTPError as error:
            error.close()
            self._record_failure(f"HTTP {error.code}")
            logger.warning("Discord incident notification failed with HTTP %s.", error.code)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            error_type = type(error).__name__
            self._record_failure(error_type)
            logger.warning("Discord incident notification failed (%s).", error_type)
        else:
            self._last_status = "sent"
            self._last_notification_at = datetime.now(timezone.utc).isoformat()
            self._last_error = None
            logger.info("Discord incident notification sent for incident %s.", _safe_text(incident.get("id"), 80))

    def _record_failure(self, safe_error: str) -> None:
        self._last_status = "failed"
        self._last_notification_at = datetime.now(timezone.utc).isoformat()
        self._last_error = safe_error

    def _send(self, payload: dict[str, Any]) -> None:
        request = urllib.request.Request(
            self._url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "DockWatch/0.2"},
            method="POST",
        )
        opener = urllib.request.build_opener(_NoRedirectHandler())
        with opener.open(request, timeout=5) as response:
            if not 200 <= response.status < 300:
                raise urllib.error.HTTPError(self._url, response.status, "Discord rejected webhook request", response.headers, None)
