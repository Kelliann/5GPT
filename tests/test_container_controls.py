import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app import container_controls, main

_TEST_AUTH = ("dockwatch-test", "test-password-for-dockwatch-only")


def _docker_fixture(state="running", healthcheck=True):
    container = Mock()
    container.id = "a" * 64
    container.short_id = "a" * 12
    container.name = "api"
    container.status = state
    container.attrs = {
        "State": {
            "Status": state,
            "Health": {
                "Status": "unhealthy",
                "Log": [{"End": "2026-01-01T00:00:00Z", "ExitCode": 1, "Output": "sensitive probe output"}],
            },
            "ExitCode": 1 if state == "exited" else 0,
            "OOMKilled": False,
        },
        "Config": {
            "Healthcheck": {"Test": ["CMD-SHELL", "curl localhost"]} if healthcheck else None,
            "Env": ["TOKEN=must-not-be-returned"],
        },
        "HostConfig": {"RestartPolicy": {"Name": "on-failure"}},
        "RestartCount": 3,
    }
    client = Mock()
    client.containers.list.return_value = [container]
    return container, client


class ContainerHealthDiagnosticsTests(unittest.TestCase):
    def test_diagnostic_reports_health_and_restart_evidence_without_probe_output_or_environment(self):
        container, client = _docker_fixture()
        with patch.object(container_controls, "_client", return_value=client):
            result = container_controls.diagnose_container_health("a" * 12)

        self.assertEqual(result["health_status"], "unhealthy")
        self.assertEqual(result["healthcheck_last_exit_code"], 1)
        self.assertEqual(result["restart_count"], 3)
        self.assertIn("signale un problème", result["summary"])
        self.assertNotIn("sensitive probe output", str(result))
        self.assertNotIn("must-not-be-returned", str(result))
        container.reload.assert_called_once()
        client.close.assert_called_once()

    def test_diagnostic_explains_when_no_healthcheck_is_configured(self):
        container, client = _docker_fixture(healthcheck=False)
        with patch.object(container_controls, "_client", return_value=client):
            result = container_controls.diagnose_container_health("a" * 12)

        self.assertEqual(result["health_status"], "not_configured")
        self.assertFalse(result["healthcheck_configured"])
        self.assertIn("aucun healthcheck", result["summary"])

    def test_invalid_identifier_is_rejected_before_connecting_to_docker(self):
        with patch.object(container_controls, "_client") as create_client:
            with self.assertRaises(container_controls.ContainerIdentifierError):
                container_controls.diagnose_container_health("api;docker")

        create_client.assert_not_called()


class ContainerRestartTests(unittest.TestCase):
    def test_running_container_is_restarted(self):
        container, client = _docker_fixture()
        with patch.object(container_controls, "_client", return_value=client):
            result = container_controls.restart_container("a" * 12)

        container.restart.assert_called_once_with(timeout=10)
        container.start.assert_not_called()
        self.assertEqual(result["action"], "restarted")
        client.close.assert_called_once()

    def test_stopped_container_is_started_from_the_same_manual_action(self):
        container, client = _docker_fixture(state="exited")
        container.start.side_effect = lambda: container.attrs["State"].update(Status="running")
        container.reload.side_effect = lambda: setattr(container, "status", container.attrs["State"]["Status"])

        with patch.object(container_controls, "_client", return_value=client):
            result = container_controls.restart_container("a" * 12)

        container.start.assert_called_once()
        container.restart.assert_not_called()
        self.assertEqual(result["action"], "started")
        self.assertEqual(result["state"], "running")


class ContainerControlApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_same_origin_restart_request_reaches_docker_control(self):
        result = {"container_id": "a" * 12, "name": "api", "state": "running", "action": "restarted"}
        monitor = SimpleNamespace(refresh=AsyncMock())
        auth_settings = SimpleNamespace(
            auth_username=_TEST_AUTH[0],
            auth_password=_TEST_AUTH[1],
            app_mode="real",
        )
        with (
            patch.object(main, "settings", auth_settings),
            patch.object(main, "monitor", monitor),
            patch.object(main, "restart_docker_container", return_value=result) as restart,
            patch.object(main, "publish"),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=main.app),
                base_url="http://127.0.0.1",
            ) as client:
                response = await client.post(
                    f"/api/containers/{'a' * 12}/restart",
                    auth=_TEST_AUTH,
                    headers={"Origin": "http://127.0.0.1"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), result)
        restart.assert_called_once_with("a" * 12)

    async def test_health_diagnostics_api_returns_the_inspection_result(self):
        result = {
            "container_id": "a" * 12,
            "health_status": "healthy",
            "healthcheck_configured": True,
            "summary": "Le healthcheck Docker indique que le conteneur est sain.",
        }
        with (
            patch.object(main, "settings", SimpleNamespace(app_mode="real")),
            patch.object(main, "diagnose_container_health", return_value=result) as diagnose,
        ):
            response = await main.container_diagnostics("a" * 12)

        self.assertEqual(response, result)
        diagnose.assert_called_once_with("a" * 12)

    async def test_health_diagnostics_api_rejects_simulation_mode(self):
        with patch.object(main, "settings", SimpleNamespace(app_mode="simulated")):
            with self.assertRaises(HTTPException) as raised:
                await main.container_diagnostics("a" * 12)

        self.assertEqual(raised.exception.status_code, 409)

    async def test_real_restart_refreshes_inventory_and_publishes_user_action(self):
        result = {"container_id": "a" * 12, "name": "api", "state": "running", "action": "restarted"}
        monitor = SimpleNamespace(refresh=AsyncMock())
        with (
            patch.object(main, "settings", SimpleNamespace(app_mode="real")),
            patch.object(main, "monitor", monitor),
            patch.object(main, "restart_docker_container", return_value=result) as restart,
            patch.object(main, "publish") as publish,
        ):
            response = await main.restart_container("a" * 12)

        self.assertEqual(response, result)
        restart.assert_called_once_with("a" * 12)
        monitor.refresh.assert_awaited_once()
        publish.assert_called_once_with({"type": "container_restarted", "data": result})

    async def test_simulation_mode_rejects_restart(self):
        with patch.object(main, "settings", SimpleNamespace(app_mode="simulated")):
            with self.assertRaises(HTTPException) as raised:
                await main.restart_container("a" * 12)

        self.assertEqual(raised.exception.status_code, 409)
