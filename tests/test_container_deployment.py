import unittest
from unittest.mock import Mock, patch

from docker.errors import ImageNotFound

from app import container_deployment


class DockerHubImageValidationTests(unittest.TestCase):
    def test_normalizes_simple_hub_names_and_tags(self) -> None:
        self.assertEqual(
            container_deployment.normalize_docker_hub_image("nginx"),
            "docker.io/library/nginx:latest",
        )
        self.assertEqual(
            container_deployment.normalize_docker_hub_image("acme/api:1.2"),
            "docker.io/acme/api:1.2",
        )
        self.assertEqual(
            container_deployment.normalize_docker_hub_image("docker.io/library/redis:7"),
            "docker.io/library/redis:7",
        )

    def test_rejects_non_hub_registries_and_digests(self) -> None:
        for image in ("ghcr.io/acme/api", "localhost:5000/api", "acme/api@sha256:" + "a" * 64):
            with self.subTest(image=image), self.assertRaises(ValueError):
                container_deployment.normalize_docker_hub_image(image)


class DockerHubDeploymentTests(unittest.TestCase):
    def test_deploys_with_loopback_ports_and_resource_limits_only(self) -> None:
        image = Mock()
        image.id = "sha256:image-id"
        image.attrs = {
            "Config": {
                "ExposedPorts": {
                    "80/tcp": {},
                    "53/udp": {},
                    "70000/tcp": {},
                    "invalid": {},
                },
            },
        }
        container = Mock()
        container.short_id = "container123"
        container.name = "dockwatch-library-nginx-abc12345"
        container.status = "running"
        container.attrs = {
            "NetworkSettings": {
                "Ports": {
                    "80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "49152"}],
                    "53/udp": [{"HostIp": "127.0.0.1", "HostPort": "49153"}],
                },
            },
        }
        client = Mock()
        client.images.pull.return_value = image
        client.containers.run.return_value = container

        with patch.object(container_deployment.docker, "from_env", return_value=client):
            result = container_deployment.deploy_docker_hub_image("nginx")

        client.images.pull.assert_called_once_with("docker.io/library/nginx:latest")
        run_options = client.containers.run.call_args.kwargs
        self.assertEqual(run_options["ports"], {
            "80/tcp": ("127.0.0.1", None),
            "53/udp": ("127.0.0.1", None),
        })
        self.assertEqual(run_options["mem_limit"], "512m")
        self.assertEqual(run_options["memswap_limit"], "512m")
        self.assertEqual(run_options["nano_cpus"], 1_000_000_000)
        self.assertNotIn("volumes", run_options)
        self.assertNotIn("environment", run_options)
        self.assertFalse(run_options.get("privileged", False))
        self.assertEqual(result["ports"][0]["host_port"], "49153")
        self.assertEqual(result["limits"], {"memory": "512m", "cpus": 1})
        client.close.assert_called_once()

    def test_missing_image_is_reported_without_hiding_error(self) -> None:
        client = Mock()
        client.images.pull.side_effect = ImageNotFound("nginx:missing")

        with patch.object(container_deployment.docker, "from_env", return_value=client):
            with self.assertRaisesRegex(container_deployment.ContainerDeploymentError, "Image introuvable"):
                container_deployment.deploy_docker_hub_image("nginx:missing")

        client.close.assert_called_once()
