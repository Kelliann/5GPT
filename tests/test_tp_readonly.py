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
from app.secrets import contains_private_information, contains_secret, redact_secrets

_TEST_AUTH = ("dockwatch-test", "test-password-for-dockwatch-only")


class DockerControlBoundaryTests(unittest.TestCase):
    def test_health_reports_read_only_access_and_no_remediation(self) -> None:
        with patch.object(main, "monitor", SimpleNamespace(connected=True, last_checked_at=None, error=None, poll_interval_seconds=5)):
            result = main.health()
        self.assertFalse(result["docker"]["read_only"])
        self.assertTrue(result["docker"]["inventory_read_only"])
        self.assertTrue(result["mcp"]["read_only"])
        self.assertTrue(result["container_deployment"]["user_initiated"])
        self.assertTrue(result["container_controls"]["user_initiated"])
        self.assertFalse(result["auto_remediation"]["enabled"])

    def test_container_actions_are_manual_and_mcp_remains_read_only(self) -> None:
        routes = {
            (method, route.path)
            for route in main.app.routes
            for method in getattr(route, "methods", set())
        }
        self.assertIn(("POST", "/api/containers/deploy"), routes)
        self.assertIn(("POST", "/api/docker/publish"), routes)
        self.assertIn(("GET", "/api/containers/{container_id}/diagnostics"), routes)
        self.assertIn(("POST", "/api/containers/{container_id}/restart"), routes)
        self.assertNotIn(("POST", "/api/containers/{container_id}/stop"), routes)
        self.assertNotIn(("DELETE", "/api/containers/{container_id}"), routes)

    def test_agent_trace_keeps_workflow_metadata_and_redacts_tool_arguments(self) -> None:
        run = {"events": []}

        main._append_agent_event(
            run,
            {
                "type": "mcp_call",
                "agent": "specialist",
                "operation": "tool_call",
                "mcp_tool": "get_container_logs",
                "status": "completed",
                "duration_ms": 31,
                "args": {"container_id": "a" * 12, "api_token": "do-not-store"},
            },
        )

        self.assertEqual(len(run["events"]), 1)
        event = run["events"][0]
        self.assertEqual(event["operation"], "tool_call")
        self.assertEqual(event["mcp_tool"], "get_container_logs")
        self.assertEqual(event["status"], "completed")
        self.assertEqual(event["duration_ms"], 31)
        self.assertIn("a" * 12, event["args"])
        self.assertNotIn("api_token", event["args"])
        self.assertNotIn("do-not-store", str(event))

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


class ApplicationSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_requires_basic_auth_and_sets_security_headers(self) -> None:
        auth_settings = SimpleNamespace(
            auth_username=_TEST_AUTH[0],
            auth_password=_TEST_AUTH[1],
            app_mode="real",
            host="127.0.0.1",
        )
        with patch.object(main, "settings", auth_settings):
            async with AsyncClient(
                transport=ASGITransport(app=main.app),
                base_url="http://127.0.0.1",
            ) as client:
                unauthorized = await client.get("/api/health")
                authorized = await client.get("/api/health", auth=_TEST_AUTH)
                ready = await client.get("/healthz")
                unauthorized_restart = await client.post(f"/api/containers/{'a' * 12}/restart")
                csrf_rejected = await client.post(
                    "/api/containers/deploy",
                    json={"image": "nginx"},
                    headers={"Origin": "http://attacker.example"},
                    auth=_TEST_AUTH,
                )
                csrf_rejected_restart = await client.post(
                    f"/api/containers/{'a' * 12}/restart",
                    headers={"Origin": "http://attacker.example"},
                    auth=_TEST_AUTH,
                )

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(unauthorized_restart.status_code, 401)
        self.assertIn("Basic", unauthorized.headers["www-authenticate"])
        self.assertEqual(unauthorized.headers["x-content-type-options"], "nosniff")
        self.assertEqual(unauthorized.headers["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", unauthorized.headers["content-security-policy"])
        self.assertEqual(authorized.status_code, 200)
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json(), {"status": "ok"})
        self.assertEqual(csrf_rejected.status_code, 403)
        self.assertEqual(csrf_rejected_restart.status_code, 403)

    async def test_local_api_without_password_is_available_only_on_loopback(self) -> None:
        with patch.object(
            main,
            "settings",
            SimpleNamespace(
                auth_username="dockwatch",
                auth_password="",
                app_mode="simulated",
                host="127.0.0.1",
                static_dir=main.settings.static_dir,
            ),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=main.app),
                base_url="http://127.0.0.1",
            ) as client:
                home = await client.get("/")
                readiness = await client.get("/healthz")
                simulated_restart = await client.post(
                    f"/api/containers/{'a' * 12}/restart",
                    headers={"Origin": "http://127.0.0.1"},
                )

        self.assertEqual(home.status_code, 200)
        self.assertEqual(readiness.status_code, 200)
        self.assertEqual(simulated_restart.status_code, 409)

        with patch.object(
            main,
            "settings",
            SimpleNamespace(
                auth_username="dockwatch",
                auth_password="",
                app_mode="simulated",
                host="0.0.0.0",
                static_dir=main.settings.static_dir,
            ),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=main.app),
                base_url="http://0.0.0.0",
            ) as client:
                exposed_home = await client.get("/")
                exposed_readiness = await client.get("/healthz")

        self.assertEqual(exposed_home.status_code, 503)
        self.assertEqual(exposed_readiness.status_code, 503)

    async def test_invalid_nonempty_password_still_fails_closed(self) -> None:
        with patch.object(
            main,
            "settings",
            SimpleNamespace(auth_username="dockwatch", auth_password="short", app_mode="real", host="127.0.0.1"),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=main.app),
                base_url="http://127.0.0.1",
            ) as client:
                blocked = await client.get("/")
                readiness = await client.get("/healthz")

        self.assertEqual(blocked.status_code, 503)
        self.assertEqual(readiness.status_code, 503)


class ContainerDeploymentApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_deploy_api_rejects_external_registries(self) -> None:
        with patch.object(
            main,
            "settings",
            SimpleNamespace(
                auth_username=_TEST_AUTH[0],
                auth_password=_TEST_AUTH[1],
                app_mode="real",
                host="127.0.0.1",
            ),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=main.app),
                base_url="http://test",
            ) as client:
                response = await client.post(
                    "/api/containers/deploy",
                    json={"image": "ghcr.io/acme/api"},
                    auth=_TEST_AUTH,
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


class IncidentRemovalTests(unittest.TestCase):
    def test_removed_previously_observed_container_creates_incident(self) -> None:
        storage = Mock()
        previous = {
            "id": "short-id",
            "name": "worker",
            "image": "example/worker:latest",
            "state": "running",
        }
        storage.save_snapshot.side_effect = [{}, {"short-id": previous}]
        storage.create_incident.side_effect = lambda incident, _: (incident, True)
        engine = IncidentEngine(storage)

        self.assertEqual(engine.observe([previous], "2026-01-01T00:00:00+00:00"), [])
        emitted = engine.observe([], "2026-01-01T00:00:05+00:00")
        removal_event = next(item["data"] for item in emitted if item["type"] == "event")
        incident = next(item["data"] for item in emitted if item["type"] == "incident")

        self.assertEqual(removal_event["event_type"], "container_removed")
        self.assertEqual(removal_event["current_state"], "removed")
        self.assertEqual(incident["container_name"], "worker")
        self.assertEqual(incident["previous_state"], "running")
        self.assertEqual(incident["event_type"], "container_removed")
        analysis = DeterministicAnalyzer().analyze(incident)
        self.assertIn("inventaire Docker", analysis["summary"])
        self.assertTrue(any("absent du dernier inventaire" in fact for fact in analysis["observed_facts"]))
        storage.save_event.assert_called_once_with(removal_event)

    def test_stopped_container_still_in_inventory_is_not_marked_removed(self) -> None:
        storage = Mock()
        running = {"id": "short-id", "name": "worker", "state": "running"}
        stopped = {**running, "state": "exited"}
        storage.save_snapshot.side_effect = [{}, {"short-id": running}]
        engine = IncidentEngine(storage)

        engine.observe([running], "2026-01-01T00:00:00+00:00")
        emitted = engine.observe([stopped], "2026-01-01T00:00:05+00:00")

        self.assertFalse(any(item["data"]["event_type"] == "container_removed" for item in emitted))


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
                patch.object(main, "settings", SimpleNamespace(
                    auth_username=_TEST_AUTH[0],
                    auth_password=_TEST_AUTH[1],
                    app_mode="real",
                    host="127.0.0.1",
                )),
                patch.object(main, "_execute_agent_run", new=runner),
            ):
                async with AsyncClient(
                    transport=ASGITransport(app=main.app),
                    base_url="http://test",
                ) as client:
                    response = await client.post(
                        "/api/agent/ask",
                        auth=_TEST_AUTH,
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

    async def test_personal_information_in_chat_is_rejected_without_echoing_it(self) -> None:
        email = "private.user@example.com"
        request = AgentQuestionInput(question=f"Mon adresse est {email}")
        with self.assertRaises(HTTPException) as raised:
            await main.ask_agents(request)
        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("Contenu refusé", raised.exception.detail)
        self.assertNotIn(email, raised.exception.detail)
        self.assertFalse(main.agent_tasks)

    async def test_personal_information_in_history_is_rejected(self) -> None:
        email = "private.user@example.com"
        request = AgentQuestionInput(
            question="Pourquoi le service a-t-il redémarré ?",
            history=[{"role": "user", "content": f"Mon adresse est {email}"}],
        )
        with self.assertRaises(HTTPException) as raised:
            await main.ask_agents(request)
        self.assertEqual(raised.exception.status_code, 422)
        self.assertNotIn(email, raised.exception.detail)
        self.assertFalse(main.agent_tasks)

    def test_secret_patterns_include_common_token_and_assignment_forms(self) -> None:
        self.assertTrue(contains_secret("password=highly-sensitive-value"))
        self.assertTrue(contains_secret("Mon mot de passe est une-valeur-confidentielle"))
        self.assertTrue(contains_secret("API key: highly-sensitive-value"))
        self.assertTrue(contains_secret("AWS_SECRET_ACCESS_KEY=highly-sensitive-value"))
        self.assertTrue(contains_secret("sk-proj-" + "B" * 24))
        self.assertFalse(contains_secret("Le jeton de diagnostic est expiré."))
        self.assertFalse(contains_secret("Pourquoi le conteneur web s’est-il arrêté ?"))
        self.assertNotIn("highly-sensitive-value", redact_secrets("password=highly-sensitive-value"))

    def test_private_information_detection_covers_contact_and_payment_data(self) -> None:
        self.assertTrue(contains_private_information("Contact: private.user@example.com"))
        self.assertTrue(contains_private_information("Téléphone: +33 6 12 34 56 78"))
        self.assertTrue(contains_private_information("Carte: 4111 1111 1111 1111"))
        self.assertFalse(contains_private_information("Pourquoi le conteneur web s’est-il arrêté ?"))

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
