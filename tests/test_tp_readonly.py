import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app import main
from app import mcp_server
from app.analysis import DeterministicAnalyzer
from app.incidents import IncidentEngine
from app.main import AgentConfigInput, AgentConnectionInput, AgentQuestionInput
from app.mcp_server import mcp
from app.secrets import contains_secret, redact_secrets


class ReadOnlyDockerTests(unittest.TestCase):
    def test_health_reports_read_only_access_and_no_remediation(self) -> None:
        with patch.object(main, "monitor", SimpleNamespace(connected=True, last_checked_at=None, error=None, poll_interval_seconds=5)):
            result = main.health()
        self.assertFalse(result["docker"]["read_only"])
        self.assertTrue(result["docker"]["inventory_read_only"])
        self.assertTrue(result["mcp"]["read_only"])
        self.assertTrue(result["container_deployment"]["user_initiated"])
        self.assertFalse(result["auto_remediation"]["enabled"])

    def test_only_user_initiated_docker_write_endpoints_are_registered(self) -> None:
        routes = {
            (method, route.path)
            for route in main.app.routes
            for method in getattr(route, "methods", set())
        }
        self.assertIn(("POST", "/api/containers/deploy"), routes)
        self.assertIn(("POST", "/api/docker/publish"), routes)
        forbidden = {
            ("POST", "/api/demo/runs"),
            ("POST", "/api/containers/{container_id}/start"),
            ("POST", "/api/containers/{container_id}/stop"),
            ("POST", "/api/containers/{container_id}/restart"),
            ("DELETE", "/api/containers/{container_id}"),
        }
        self.assertFalse(forbidden & routes)

    def test_mcp_exposes_only_read_only_diagnostic_tools(self) -> None:
        tools = asyncio.run(mcp.list_tools())
        self.assertEqual(
            {tool.name for tool in tools},
            {"list_containers", "get_container_logs", "get_container_stats", "get_container_health"},
        )

    def test_container_health_tool_returns_restart_and_health_status_only(self) -> None:
        container = Mock()
        container.short_id = "a" * 12
        container.id = "a" * 64
        container.name = "api"
        container.status = "running"
        container.attrs = {
            "State": {
                "Status": "running",
                "Health": {"Status": "unhealthy", "Log": [{"Output": "sensitive probe output"}]},
                "ExitCode": 1,
                "OOMKilled": False,
                "Error": "",
            },
            "Config": {
                "Healthcheck": {"Test": ["CMD-SHELL", "curl localhost"]},
                "Env": ["TOKEN=must-not-be-returned"],
            },
            "HostConfig": {"RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 4}},
            "RestartCount": 3,
        }
        client = Mock()
        client.containers.list.return_value = [container]

        with patch.object(mcp_server, "_client", return_value=client):
            result = mcp_server.get_container_health(container.short_id)

        self.assertEqual(result["health_status"], "unhealthy")
        self.assertEqual(result["restart_policy"], "on-failure")
        self.assertEqual(result["restart_count"], 3)
        self.assertNotIn("sensitive probe output", json.dumps(result))
        self.assertNotIn("must-not-be-returned", json.dumps(result))
        client.close.assert_called_once()


class ContainerDeploymentApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_deploy_api_rejects_external_registries(self) -> None:
        async with AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/containers/deploy",
                json={"image": "ghcr.io/acme/api"},
            )
        self.assertEqual(response.status_code, 422)

    async def test_manual_deployment_endpoint_returns_container_details(self) -> None:
        result = {
            "id": "container123",
            "name": "dockwatch-library-nginx-abc12345",
            "image": "docker.io/library/nginx:latest",
            "status": "running",
            "ports": [],
            "limits": {"memory": "512m", "cpus": 1},
        }
        monitor = SimpleNamespace(refresh=AsyncMock())
        with (
            patch.object(main, "settings", SimpleNamespace(app_mode="real")),
            patch.object(main, "monitor", monitor),
            patch.object(main, "deploy_docker_hub_image", return_value=result) as deploy,
            patch.object(main, "publish") as publish,
        ):
            response = await main.deploy_container(main.ContainerDeployInput(image="nginx"))

        self.assertEqual(response, result)
        deploy.assert_called_once_with("docker.io/library/nginx:latest")
        monitor.refresh.assert_awaited_once()
        publish.assert_called_once_with({"type": "container_deployed", "data": result})

    async def test_simulation_mode_refuses_real_deployments(self) -> None:
        with patch.object(main, "settings", SimpleNamespace(app_mode="simulated")):
            with self.assertRaises(HTTPException) as raised:
                await main.deploy_container(main.ContainerDeployInput(image="nginx"))
        self.assertEqual(raised.exception.status_code, 409)


class ReadOnlyDockerEvidenceTests(unittest.TestCase):
    def test_container_without_healthcheck_reports_not_configured(self) -> None:
        container = Mock()
        container.short_id = "b" * 12
        container.name = "worker"
        container.status = "exited"
        container.attrs = {
            "State": {"Status": "exited", "Health": None, "ExitCode": 7},
            "Config": {"Healthcheck": None},
            "HostConfig": {"RestartPolicy": None},
        }
        client = Mock()
        client.containers.list.return_value = [container]

        with patch.object(mcp_server, "_client", return_value=client):
            result = mcp_server.get_container_health(container.short_id)

        self.assertEqual(result["health_status"], "not_configured")
        self.assertFalse(result["healthcheck_configured"])
        self.assertEqual(result["restart_policy"], "no")

    def test_incident_retains_docker_exit_evidence_for_diagnosis(self) -> None:
        storage = Mock()
        running = {"id": "short-id", "name": "worker", "state": "running"}
        stopped = {
            **running,
            "state": "exited",
            "exit_code": 137,
            "container_error": "memory limit exceeded",
            "oom_killed": True,
        }
        storage.save_snapshot.side_effect = [{}, {"short-id": running}]
        storage.create_incident.side_effect = lambda incident, _: (incident, True)
        engine = IncidentEngine(storage)
        engine.observe([running], "2026-01-01T00:00:00+00:00")
        events = engine.observe([stopped], "2026-01-01T00:00:05+00:00")
        incident = next(event["data"] for event in events if event["type"] == "incident")

        self.assertEqual(incident["exit_code"], 137)
        self.assertTrue(incident["oom_killed"])
        analysis = DeterministicAnalyzer().analyze(incident)
        self.assertTrue(any("OOMKilled=true" in fact for fact in analysis["observed_facts"]))
        self.assertIn("dépassement mémoire", analysis["hypotheses"][0]["text"])


class AgentSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_connection_defaults_to_nemotron(self) -> None:
        connection = AgentConnectionInput(provider="openrouter")
        self.assertEqual(connection.model, "nvidia/nemotron-3.5-lightning:free")

    async def test_agent_run_reports_empty_answer_instead_of_provider_error(self) -> None:
        class FakeInput:
            def __init__(self) -> None:
                self.payload = b""

            def write(self, _payload: bytes) -> None:
                self.payload = _payload

            async def drain(self) -> None:
                pass

            def close(self) -> None:
                pass

        class FakeOutput:
            def __init__(self, lines: list[bytes]) -> None:
                self.lines = iter(lines)

            async def readline(self) -> bytes:
                return next(self.lines, b"")

            async def read(self) -> bytes:
                return b""

        class FakeProcess:
            def __init__(self) -> None:
                self.stdin = FakeInput()
                self.stdout = FakeOutput([b'{"type":"done","answer":""}\n'])
                self.stderr = FakeOutput([])
                self.returncode = None

            async def wait(self) -> int:
                self.returncode = 0
                return 0

        run = {"status": "running", "answer": "", "events": []}
        process = FakeProcess()
        with (
            patch.object(main, "agent_runs", {"empty-answer": run}),
            patch.object(main, "agent_tasks", {}),
            patch.object(main.asyncio, "create_subprocess_exec", new=AsyncMock(return_value=process)),
        ):
            await main._execute_agent_run(
                "empty-answer",
                "question",
                [],
                "specialist",
                [{"role": "user", "content": "previous message"}],
            )

        self.assertEqual(run["status"], "failed")
        self.assertIn("sans réponse textuelle", run["error"])
        self.assertNotIn("configuration du fournisseur", run["error"])
        self.assertEqual(json.loads(process.stdin.payload)["role"], "specialist")
        self.assertEqual(json.loads(process.stdin.payload)["history"], [{"role": "user", "content": "previous message"}])

    async def test_agent_question_accepts_the_packages_used_by_pi_and_mcp_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "node_modules" / "@earendil-works" / "pi-coding-agent").mkdir(parents=True)
            (root / "node_modules" / "typebox").mkdir(parents=True)
            runs: dict[str, dict] = {}
            runner = AsyncMock()
            history = [{"role": "user", "content": "Le conteneur redémarre depuis hier."}]
            with (
                patch.object(main, "PROJECT_ROOT", root),
                patch.object(main, "agent_runs", runs),
                patch.object(main, "agent_tasks", {}),
                patch.object(main, "agent_connections", [
                    {"provider": "openrouter", "model": "auto", "api_key": "shared-test-key"},
                    {"provider": "openrouter", "model": "auto", "api_key": "shared-test-key"},
                ]),
                patch.object(main, "_execute_agent_run", new=runner),
            ):
                async with AsyncClient(
                    transport=ASGITransport(app=main.app),
                    base_url="http://test",
                ) as client:
                    response = await client.post(
                        "/api/agent/ask",
                        json={
                            "question": "Quels sont les indices ?",
                            "role": "specialist",
                            "history": history,
                        },
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "queued")
                await asyncio.gather(*main.agent_tasks.values())
            run_id = response.json()["run_id"]
            self.assertEqual(runs[run_id]["role"], "specialist")
            runner.assert_awaited_once()
            self.assertEqual(runner.await_args.args[1], "Quels sont les indices ?")
            self.assertEqual(runner.await_args.args[3:], ("specialist", history))

    def test_agent_question_defaults_to_orchestrator(self) -> None:
        request = AgentQuestionInput(question="Explique l’état du conteneur api.")
        self.assertEqual(request.role, "orchestrator")
        self.assertEqual(request.history, [])

    async def test_agent_question_requires_one_shared_openrouter_key(self) -> None:
                with (
                    patch.object(main, "agent_connections", [
                        {"provider": "openrouter", "model": "auto", "api_key": "coordinator-key"},
                        {"provider": "openrouter", "model": "auto", "api_key": "specialist-key"},
                    ]),
                    patch.object(main, "agent_runs", {}),
                    patch.object(main, "agent_tasks", {}),
                ):
                    with self.assertRaises(HTTPException) as raised:
                        await main.ask_agents(AgentQuestionInput(question="Explique l’état du conteneur api."))
                self.assertEqual(raised.exception.status_code, 409)
                self.assertIn("une seule clé", raised.exception.detail)
                self.assertFalse(main.agent_tasks)

    async def test_agent_question_rejects_concurrent_runs(self) -> None:
        with (
            patch.object(main, "agent_connections", [
                {"provider": "openrouter", "model": main.DEFAULT_AGENT_MODEL, "api_key": "shared-key"},
                {"provider": "openrouter", "model": main.DEFAULT_AGENT_MODEL, "api_key": "shared-key"},
            ]),
            patch.object(main, "agent_tasks", {"already-running": object()}),
        ):
            with self.assertRaises(HTTPException) as raised:
                await main.ask_agents(AgentQuestionInput(question="Explique l’état du conteneur api."))
        self.assertEqual(raised.exception.status_code, 429)
        self.assertIn("déjà en cours", raised.exception.detail)

    async def test_secret_question_is_rejected_without_echoing_secret(self) -> None:
        secret = "sk-ant-" + "A" * 24
        configured = [
            {"provider": "openrouter", "model": "auto", "api_key": "temporary"},
            {"provider": "anthropic", "model": "auto", "api_key": "temporary"},
        ]
        with patch.object(main, "agent_connections", configured):
            with self.assertRaises(HTTPException) as raised:
                await main.ask_agents(AgentQuestionInput(question=f"please use {secret}"))
        self.assertEqual(raised.exception.status_code, 422)
        self.assertNotIn(secret, str(raised.exception.detail))
        self.assertFalse(main.agent_tasks)

    async def test_secret_in_chat_history_is_rejected_without_echoing_secret(self) -> None:
        secret = "sk-or-v1-" + "C" * 24
        configured = [
            {"provider": "openrouter", "model": "auto", "api_key": "temporary"},
            {"provider": "openrouter", "model": "auto", "api_key": "temporary"},
        ]
        request = AgentQuestionInput(
            question="Pourquoi le service a-t-il redémarré ?",
            role="specialist",
            history=[{"role": "user", "content": f"Voici la clé {secret}"}],
        )
        with patch.object(main, "agent_connections", configured):
            with self.assertRaises(HTTPException) as raised:
                await main.ask_agents(request)
        self.assertEqual(raised.exception.status_code, 422)
        self.assertNotIn(secret, str(raised.exception.detail))
        self.assertFalse(main.agent_tasks)

    def test_secret_patterns_include_common_token_and_assignment_forms(self) -> None:
        self.assertTrue(contains_secret("password=highly-sensitive-value"))
        self.assertTrue(contains_secret("AWS_SECRET_ACCESS_KEY=highly-sensitive-value"))
        self.assertTrue(contains_secret("sk-proj-" + "B" * 24))
        self.assertFalse(contains_secret("Pourquoi le conteneur web s’est-il arrêté ?"))
        self.assertNotIn("highly-sensitive-value", redact_secrets("password=highly-sensitive-value"))

    def test_provider_configuration_never_returns_api_keys(self) -> None:
        secret = "only-memory-test-key"
        request = AgentConfigInput(
            coordinator=AgentConnectionInput(provider="openrouter", api_key=secret),
            specialist=AgentConnectionInput(provider="openrouter", api_key=secret),
        )
        with patch.object(main, "agent_connections", [
            {"provider": "openrouter", "model": "auto", "api_key": ""},
            {"provider": "openrouter", "model": "auto", "api_key": ""},
        ]):
            result = main.update_agent_config(request)
        self.assertTrue(result["coordinator"]["key_configured"])
        self.assertTrue(result["specialist"]["key_configured"])
        self.assertTrue(result["shared_key_configured"])
        self.assertNotIn(secret, repr(result))
        self.assertEqual(result["key_storage"], "memory_only")

    def test_agents_share_one_openrouter_key_and_keep_separate_models(self) -> None:
        configured = [
            {"provider": "openrouter", "model": "openai/gpt-4o-mini", "api_key": ""},
            {"provider": "openrouter", "model": "anthropic/claude-3.5-haiku", "api_key": ""},
        ]
        with patch.object(main, "agent_connections", configured):
            result = main.update_agent_config(AgentConfigInput(
                coordinator=AgentConnectionInput(
                    provider="openrouter",
                    model="openai/gpt-4o-mini",
                    api_key="coordinator-openrouter-key",
                ),
                specialist=AgentConnectionInput(
                    provider="openrouter",
                    model="anthropic/claude-3.5-haiku",
                    api_key="coordinator-openrouter-key",
                ),
            ))
            self.assertEqual(result["coordinator"]["provider"], "openrouter")
            self.assertEqual(result["specialist"]["provider"], "openrouter")
            self.assertEqual(result["coordinator"]["model"], "openai/gpt-4o-mini")
            self.assertEqual(result["specialist"]["model"], "anthropic/claude-3.5-haiku")
            self.assertTrue(result["coordinator"]["key_configured"])
            self.assertTrue(result["specialist"]["key_configured"])
            self.assertTrue(result["shared_key_configured"])
            self.assertNotIn("coordinator-openrouter-key", repr(result))

            preserved = main.update_agent_config(AgentConfigInput(
                coordinator=AgentConnectionInput(provider="openrouter", model="openai/gpt-4o-mini"),
                specialist=AgentConnectionInput(provider="openrouter", model="anthropic/claude-3.5-haiku"),
            ))
            self.assertEqual(main.agent_connections[0]["api_key"], "coordinator-openrouter-key")
            self.assertEqual(main.agent_connections[1]["api_key"], "coordinator-openrouter-key")
            self.assertTrue(preserved["coordinator"]["key_configured"])
            self.assertTrue(preserved["specialist"]["key_configured"])

            with self.assertRaises(HTTPException) as raised:
                main.update_agent_config(AgentConfigInput(
                    coordinator=AgentConnectionInput(provider="openrouter", api_key="first-key"),
                    specialist=AgentConnectionInput(provider="openrouter", api_key="second-key"),
                ))
            self.assertEqual(raised.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
