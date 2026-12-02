import argparse
import csv
import json
import re
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MEMORY_UNITS = {
    "B": 1,
    "kB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
}


def _docker_compose_prefix(variant: str) -> list[str]:
    command = ["docker", "compose", "-f", "docker-compose.yml"]
    if variant == "v2":
        command.extend(["-f", "docker-compose.v2.yml"])
    return command


def _container_id(variant: str) -> str:
    result = subprocess.run(
        _docker_compose_prefix(variant) + ["ps", "-q", "dockwatch"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    container_id = result.stdout.strip()
    if not container_id:
        raise RuntimeError(f"Le service DockWatch de {variant.upper()} n’est pas démarré.")
    return container_id


def _memory_mib(value: str) -> float:
    match = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", value)
    if not match or match.group(2) not in MEMORY_UNITS:
        raise ValueError(f"Format de mémoire Docker inattendu : {value!r}")
    return float(match.group(1)) * MEMORY_UNITS[match.group(2)] / (1024**2)


def _sample(container_id: str) -> tuple[float, float]:
    result = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}", container_id],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    stats = json.loads(result.stdout.strip())
    cpu_match = re.fullmatch(r"\s*([\d.]+)%\s*", stats["CPUPerc"])
    if not cpu_match:
        raise ValueError(f"Format CPU Docker inattendu : {stats['CPUPerc']!r}")
    memory_usage = stats["MemUsage"].split("/", maxsplit=1)[0]
    return float(cpu_match.group(1)), _memory_mib(memory_usage)


def benchmark(variant: str, samples: int, interval_seconds: float, output: Path) -> None:
    container_id = _container_id(variant)
    rows = []
    for index in range(samples):
        cpu_percent, memory_mib = _sample(container_id)
        rows.append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "variant": variant,
                "cpu_percent": f"{cpu_percent:.3f}",
                "memory_mib": f"{memory_mib:.3f}",
            }
        )
        if index + 1 < samples:
            time.sleep(interval_seconds)

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    cpu_values = [float(row["cpu_percent"]) for row in rows]
    memory_values = [float(row["memory_mib"]) for row in rows]
    print(f"{variant.upper()} — {samples} échantillons, résultat : {output}")
    print(f"CPU moyen : {statistics.mean(cpu_values):.2f}%")
    print(f"Mémoire moyenne : {statistics.mean(memory_values):.1f} MiB")
    print(f"Mémoire maximale : {max(memory_values):.1f} MiB")


def main() -> None:
    parser = argparse.ArgumentParser(description="Échantillonne les ressources du service DockWatch.")
    parser.add_argument("--variant", choices=("v1", "v2"), required=True)
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.samples < 1 or args.interval < 0:
        parser.error("--samples doit être positif et --interval ne peut pas être négatif.")
    output = args.output or PROJECT_ROOT / "data" / f"benchmark-{args.variant}.csv"
    benchmark(args.variant, args.samples, args.interval, output)


if __name__ == "__main__":
    main()
