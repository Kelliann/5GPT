import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from app import docker_hub_publish
from app import main

_TEST_AUTH = ("dockwatch-test", "test-password-for-dockwatch-only")


def project_archive(files: dict[str, str]) -> bytes:
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return content.getvalue()


class DockerHubPublishValidationTests(unittest.TestCase):
    def test_validates_destination_names_and_tags(self) -> None:
        self.assertEqual(
            docker_hub_publish.validate_publish_target("DockUser", "MyOrg", "my_app", "v1.2"),
            ("DockUser", "myorg", "my_app", "v1.2"),
        )
        for values in (
            ("user", "org/name", "app", "latest"),
            ("user", "org", "../app", "latest"),
            ("user", "org", "app", "tag with spaces"),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                docker_hub_publish.validate_publish_target(*values)

    def test_rejects_archive_path_traversal(self) -> None:
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr("../outside.txt", "not allowed")

        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaisesRegex(ValueError, "chemin de fichier interdit"):
                docker_hub_publish._extract_project_archive(content.getvalue(), Path(temporary_directory))
            self.assertFalse((Path(temporary_directory).parent / "outside.txt").exists())

    def test_builds_and_pushes_one_dockerfile_image_with_temporary_login(self) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []

        def capture_command(command: list[str], **kwargs: object) -> None:
            calls.append((command, kwargs))

        with (
            patch.object(docker_hub_publish.shutil, "which", return_value="docker"),
            patch.object(docker_hub_publish, "_run_docker_command", side_effect=capture_command),
        ):
            result = docker_hub_publish.publish_docker_hub_project(
                project_archive({"Dockerfile": "FROM scratch"}),
                build_mode="dockerfile",
                dockerfile_path="Dockerfile",
                compose_path="compose.yaml",
                username="dockuser",
                namespace="dockuser",
                repository="dockwatch",
                tag="test",
                access_token="synthetic-access-token",
            )

        self.assertEqual(result, {
            "status": "published",
            "build_mode": "dockerfile",
            "images": ["docker.io/dockuser/dockwatch:test"],
        })
        self.assertEqual([call[0][1] for call in calls], ["login", "build", "push"])
        self.assertEqual(calls[0][1]["stdin"], "synthetic-access-token")
        self.assertTrue(all("synthetic-access-token" not in " ".join(call[0]) for call in calls))
        self.assertNotIn("synthetic-access-token", json.dumps(result))
        self.assertNotIn(
            "synthetic-access-token",
            json.dumps(calls[0][1]["environment"]),
        )
        self.assertFalse(Path(calls[0][1]["environment"]["DOCKER_CONFIG"]).exists())

    def test_compose_rewrites_built_services_and_ignores_image_only_services(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            api_directory = root / "api"
            api_directory.mkdir()
            (root / "Dockerfile").write_text("FROM scratch", encoding="utf-8")
            (api_directory / "Dockerfile").write_text("FROM scratch", encoding="utf-8")
            compose_path = root / "compose.yaml"
            compose_path.write_text(
                "services:\n"
                "  web:\n"
                "    image: upstream/ignored\n"
                "    build: .\n"
                "  api:\n"
                "    build:\n"
                "      context: ./api\n"
                "  cache:\n"
                "    image: redis:7\n",
                encoding="utf-8",
            )
            compose_config = {
                "services": {
                    "web": {
                        "image": "upstream/ignored",
                        "build": {"context": str(root), "dockerfile": str(root / "Dockerfile")},
                    },
                    "api": {
                        "build": {
                            "context": str(api_directory),
                            "dockerfile": str(api_directory / "Dockerfile"),
                        },
                    },
                    "cache": {"image": "redis:7"},
                },
            }
            completed = CompletedProcess([], 0, json.dumps(compose_config), "")
            normalized_root = Path(temporary_directory) / "temporary"
            normalized_root.mkdir()

            with patch.object(docker_hub_publish.subprocess, "run", return_value=completed):
                normalized_file, images = docker_hub_publish._compose_configuration(
                    "docker",
                    compose_path,
                    root,
                    normalized_root,
                    {"DOCKER_CONFIG": str(normalized_root)},
                    "dockuser",
                    "dockwatch",
                    "latest",
                    "synthetic-access-token",
                )
                normalized = json.loads(normalized_file.read_text(encoding="utf-8"))
        self.assertEqual(images, [
            "docker.io/dockuser/dockwatch-web:latest",
            "docker.io/dockuser/dockwatch-api:latest",
        ])
        self.assertEqual(set(normalized["services"]), {"web", "api"})
        self.assertEqual(normalized["services"]["web"]["image"], images[0])


class DockerHubPublishApiTests(unittest.IsolatedAsyncioTestCase):
    async def _publish(self, data: dict[str, str], *, origin: str | None = None):
        headers = {"Origin": origin} if origin else {}
        async with AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://127.0.0.1",
            auth=_TEST_AUTH,
        ) as client:
            return await client.post(
                "/api/docker/publish",
                data=data,
                files={"archive": ("project.zip", b"synthetic zip bytes", "application/zip")},
                headers=headers,
            )

    async def test_publish_requires_explicit_confirmation(self) -> None:
        form = {
            "build_mode": "dockerfile",
            "username": "dockuser",
            "namespace": "dockuser",
            "repository": "dockwatch",
            "tag": "latest",
            "access_token": "synthetic-access-token",
        }
        with patch.object(main, "settings", SimpleNamespace(
            auth_username=_TEST_AUTH[0],
            auth_password=_TEST_AUTH[1],
            app_mode="real",
            host="127.0.0.1",
        )):
            response = await self._publish(form)

        self.assertEqual(response.status_code, 422)
        self.assertIn("Confirmez", response.json()["detail"])

    async def test_publish_api_forwards_user_inputs_without_returning_credentials(self) -> None:
        token = "synthetic-access-token"
        result = {
            "status": "published",
            "build_mode": "dockerfile",
            "images": ["docker.io/dockuser/dockwatch:latest"],
        }
        form = {
            "build_mode": "dockerfile",
            "username": "dockuser",
            "namespace": "dockuser",
            "repository": "dockwatch",
            "tag": "latest",
            "access_token": token,
            "confirmed": "true",
        }
        with (
            patch.object(main, "settings", SimpleNamespace(
                auth_username=_TEST_AUTH[0],
                auth_password=_TEST_AUTH[1],
                app_mode="real",
                host="127.0.0.1",
            )),
            patch.object(main, "publish_docker_hub_project", return_value=result) as publish,
        ):
            response = await self._publish(form)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), result)
        self.assertNotIn(token, response.text)
        self.assertEqual(publish.call_args.kwargs["access_token"], token)

    async def test_publish_api_rejects_non_local_bind_and_cross_origin_posts(self) -> None:
        form = {
            "build_mode": "dockerfile",
            "username": "dockuser",
            "namespace": "dockuser",
            "repository": "dockwatch",
            "tag": "latest",
            "access_token": "synthetic-access-token",
            "confirmed": "true",
        }
        with patch.object(main, "settings", SimpleNamespace(
            auth_username=_TEST_AUTH[0],
            auth_password=_TEST_AUTH[1],
            app_mode="real",
            host="0.0.0.0",
        )):
            response = await self._publish(form)
        self.assertEqual(response.status_code, 403)

        with patch.object(main, "settings", SimpleNamespace(
            auth_username=_TEST_AUTH[0],
            auth_password=_TEST_AUTH[1],
            app_mode="real",
            host="127.0.0.1",
        )):
            response = await self._publish(form, origin="http://attacker.example")
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
