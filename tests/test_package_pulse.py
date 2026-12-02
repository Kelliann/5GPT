import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.package_pulse import build_archive


class PulsePackagingTests(unittest.TestCase):
    def test_archive_includes_deliverables_and_excludes_secrets_and_local_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            for file in (
                "Dockerfile",
                "README.md",
                "docker-compose.yml",
                "docs/proofs.md",
                ".env",
                ".env.example",
                "data/app.db",
                ".venv/secret.txt",
                "src/main.py",
            ):
                path = root / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"fixture for {file}", encoding="utf-8")

            output = root.parent / "project.zip"
            file_count = build_archive(root, output)
            self.assertEqual(file_count, 6)
            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
            self.assertIn("project/.env.example", names)
            self.assertIn("project/src/main.py", names)
            self.assertNotIn("project/.env", names)
            self.assertNotIn("project/data/app.db", names)
            self.assertNotIn("project/.venv/secret.txt", names)


if __name__ == "__main__":
    unittest.main()
