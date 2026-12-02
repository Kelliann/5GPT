import argparse
import zipfile
from pathlib import Path


EXCLUDED_DIRECTORIES = {
    ".git",
    ".venv",
    "__pycache__",
    "data",
    "dist",
    "node_modules",
    ".pytest_cache",
}
EXCLUDED_SUFFIXES = {".db", ".key", ".pem", ".p12", ".pfx", ".sqlite", ".sqlite3"}
EXCLUDED_FILES = {"app/static/agent-avatars.js"}
REQUIRED_FILES = {
    "Dockerfile",
    "README.md",
    "docker-compose.yml",
    "docs/proofs.md",
}


def should_include(relative_path: Path) -> bool:
    parts = relative_path.parts
    name = relative_path.name
    if any(part in EXCLUDED_DIRECTORIES for part in parts):
        return False
    if relative_path.as_posix() in EXCLUDED_FILES:
        return False
    if name == ".env.example":
        return True
    if name == ".env" or name.endswith(".env") or name.startswith(".env."):
        return False
    if relative_path.suffix.lower() in EXCLUDED_SUFFIXES or name.endswith(".zip"):
        return False
    return True


def build_archive(project_root: Path, output: Path) -> int:
    project_root = project_root.resolve()
    output = output.resolve()
    missing = sorted(file for file in REQUIRED_FILES if not (project_root / file).is_file())
    if missing:
        raise FileNotFoundError(f"Livrables requis manquants : {', '.join(missing)}")

    included = []
    for path in project_root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(project_root)
        if should_include(relative):
            included.append((path, relative))

    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path, relative in included:
            archive.write(path, Path(project_root.name) / relative)
    return len(included)


def main() -> None:
    parser = argparse.ArgumentParser(description="Prépare un ZIP Pulse sans secrets ni données locales.")
    parser.add_argument("--output", type=Path, default=Path("dist/5GPT_Project.zip"))
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[1]
    output = args.output if args.output.is_absolute() else project_root / args.output
    count = build_archive(project_root, output)
    print(f"Archive créée : {output} ({count} fichiers)")
    print("Vérifiez les preuves, le lien Docker Hub et les exclusions avant le dépôt sur Pulse.")


if __name__ == "__main__":
    main()
