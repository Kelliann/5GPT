import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = PROJECT_ROOT / "scripts" / "docker-entrypoint.py"


class DockerEntrypointTests(unittest.TestCase):
    def run_entrypoint(self, password_file: Path, configured_password: str = "") -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment["APP_AUTH_PASSWORD"] = configured_password
        environment["APP_AUTH_PASSWORD_FILE"] = str(password_file)
        password_file.parent.mkdir(parents=True, exist_ok=True)
        child_script = password_file.parent / "print_password.py"
        child_script.write_text(
            "import os\nprint(os.environ['APP_AUTH_PASSWORD'])\n",
            encoding="utf-8",
        )
        command = [
            sys.executable,
            str(ENTRYPOINT),
            sys.executable,
            str(child_script),
        ]
        return subprocess.run(command, env=environment, capture_output=True, text=True, check=False)

    def test_generates_persistent_password_and_prints_it_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            password_file = Path(directory) / "auth" / "password"
            first = self.run_entrypoint(password_file)
            self.assertEqual(first.returncode, 0, first.stderr)
            password = password_file.read_text(encoding="utf-8").strip()
            self.assertGreaterEqual(len(password), 16)
            self.assertIn(f"Mot de passe : {password}", first.stdout)
            self.assertEqual(first.stdout.splitlines()[-1], password)

            second = self.run_entrypoint(password_file)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertNotIn("identifiants initiaux", second.stdout)
            self.assertEqual(second.stdout.strip(), password)

    def test_uses_custom_password_without_creating_a_password_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            password_file = Path(directory) / "password"
            result = self.run_entrypoint(password_file, "custom-test-password-with-32-chars")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "custom-test-password-with-32-chars")
            self.assertFalse(password_file.exists())

    def test_rejects_an_invalid_persisted_password(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            password_file = Path(directory) / "password"
            password_file.write_text("short\n", encoding="utf-8")
            result = self.run_entrypoint(password_file)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ne contient pas un mot de passe valide", result.stderr)


if __name__ == "__main__":
    unittest.main()
