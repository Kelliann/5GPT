import asyncio
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from app import main
from app.config import Settings, _load_project_env
from app.discord_webhook import DiscordWebhookNotifier, build_incident_payload, validate_webhook_url


class ProjectEnvTests(unittest.TestCase):
    def test_dotenv_loads_values_without_overriding_process_environment(self) -> None:
        variable = "DOCKWATCH_TEST_ENV_VALUE"
        with tempfile.TemporaryDirectory() as temporary_directory:
            env_file = Path(temporary_directory) / ".env"
            env_file.write_text(f"{variable}=loaded-from-file\n", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop(variable, None)
                _load_project_env(env_file)
                self.assertEqual(os.environ[variable], "loaded-from-file")

            with patch.dict(os.environ, {variable: "existing-process-value"}, clear=False):
                _load_project_env(env_file)
                self.assertEqual(os.environ[variable], "existing-process-value")


class DiscordWebhookTests(unittest.TestCase):
    def test_only_discord_https_webhook_urls_are_accepted(self) -> None:
        self.assertTrue(validate_webhook_url("https://discord.com/api/webhooks/123456/fake-token"))
        for url in (
            "http://discord.com/api/webhooks/123456/fake-token",
            "https://example.com/api/webhooks/123456/fake-token",
            "https://discord.com.evil.example/api/webhooks/123456/fake-token",
            "https://discord.com:8443/api/webhooks/123456/fake-token",
            "https://discord.com/api/webhooks/123456/fake-token?redirect=https://example.com",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_webhook_url(url)

    def test_incident_payload_excludes_logs_and_disables_mentions(self) -> None:
        incident = {
            "id": "incident-1",
            "container_name": "@everyone api",
            "event_type": "container_crashed",
            "previous_state": "running",
            "current_state": "dead",
            "exit_code": 137,
            "oom_killed": True,
            "detected_at": "2026-12-01T08:00:00+00:00",
            "log_excerpt": "private log content",
        }

        payload = build_incident_payload(incident)

        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertIn("@everyone api", payload["embeds"][0]["description"])
        self.assertNotIn("private log content", json.dumps(payload))
        self.assertIn("137", json.dumps(payload))

    def test_notification_posts_payload_and_reports_success_without_leaking_url(self) -> None:
        webhook_url = "https://discord.com/api/webhooks/123456/fake-token"
        response = MagicMock()
        response.status = 204
        response.__enter__.return_value = response
        opener = Mock()
        opener.open.return_value = response
        notifier = DiscordWebhookNotifier(webhook_url)

        with patch("app.discord_webhook.urllib.request.build_opener", return_value=opener):
            asyncio.run(notifier.notify_incident({"id": "incident-1", "container_name": "api"}))

        sent_request = opener.open.call_args.args[0]
        payload = json.loads(sent_request.data)
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(notifier.health()["last_delivery"], "sent")
        self.assertNotIn("fake-token", json.dumps(notifier.health()))

    def test_http_failure_is_reported_without_exposing_webhook_token(self) -> None:
        webhook_url = "https://discord.com/api/webhooks/123456/fake-token"
        opener = Mock()
        opener.open.side_effect = urllib.error.HTTPError(webhook_url, 503, "failed", {}, None)
        notifier = DiscordWebhookNotifier(webhook_url)

        with patch("app.discord_webhook.urllib.request.build_opener", return_value=opener):
            asyncio.run(notifier.notify_incident({"id": "incident-1"}))

        status = notifier.health()
        self.assertEqual(status["last_delivery"], "failed")
        self.assertEqual(status["last_error"], "HTTP 503")
        self.assertNotIn("fake-token", json.dumps(status))

    def test_invalid_configuration_is_reported_without_attempting_delivery(self) -> None:
        notifier = DiscordWebhookNotifier("https://example.com/webhook/secret")

        asyncio.run(notifier.notify_incident({"id": "incident-1"}))

        self.assertEqual(notifier.health()["status"], "invalid_configuration")
        self.assertEqual(notifier.health()["last_delivery"], "not_sent")

    def test_health_reports_webhook_state_without_returning_url(self) -> None:
        notifier = DiscordWebhookNotifier("https://discord.com/api/webhooks/123456/fake-token")

        with patch.object(main, "discord_notifier", notifier):
            health = main.health()

        self.assertEqual(health["discord"]["status"], "ready")
        self.assertNotIn("fake-token", json.dumps(health))

    def test_webhook_url_is_not_in_settings_representation(self) -> None:
        settings = Settings(discord_webhook_url="https://discord.com/api/webhooks/123456/fake-token")

        self.assertNotIn("fake-token", repr(settings))


class DiscordWebhookTriggerTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_incident_is_scheduled_for_discord(self) -> None:
        incident = {"id": "incident-1"}
        emitted = [{"type": "incident", "data": incident}]
        monitor = Mock(connected=True, containers=[], last_checked_at="2026-12-01T08:00:00+00:00")
        monitor.refresh = AsyncMock()

        with (
            patch.object(main, "monitor", monitor),
            patch.object(main.engine, "observe", return_value=emitted),
            patch.object(main, "schedule_analysis") as schedule_analysis,
            patch.object(main, "schedule_discord_notification") as schedule_discord,
            patch("app.main.asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError)),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await main.supervise()

        schedule_analysis.assert_called_once_with("incident-1")
        schedule_discord.assert_called_once_with(incident)


if __name__ == "__main__":
    unittest.main()
