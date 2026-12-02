import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.benchmark_resources import _memory_mib, benchmark


class ResourceBenchmarkTests(unittest.TestCase):
    def test_converts_docker_memory_units_to_mib(self) -> None:
        self.assertAlmostEqual(_memory_mib("1 GiB"), 1024)
        self.assertAlmostEqual(_memory_mib("512 MiB"), 512)
        self.assertAlmostEqual(_memory_mib("1024 kB"), 0.9765625)

    def test_writes_samples_and_reports_summary_without_docker(self) -> None:
        command_results = [
            type("Result", (), {"stdout": "container-id\n"})(),
            type("Result", (), {"stdout": '{"CPUPerc":"2.00%","MemUsage":"32MiB / 1GiB"}'})(),
            type("Result", (), {"stdout": '{"CPUPerc":"4.00%","MemUsage":"48MiB / 1GiB"}'})(),
        ]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "benchmark.csv"
            with patch("scripts.benchmark_resources.subprocess.run", side_effect=command_results), patch(
                "scripts.benchmark_resources.time.sleep"
            ):
                benchmark("v1", 2, 0, output)

            with output.open(encoding="utf-8", newline="") as csv_file:
                rows = list(csv.DictReader(csv_file))
            self.assertEqual(len(rows), 2)
            self.assertEqual([row["cpu_percent"] for row in rows], ["2.000", "4.000"])
            self.assertEqual([row["memory_mib"] for row in rows], ["32.000", "48.000"])


if __name__ == "__main__":
    unittest.main()
