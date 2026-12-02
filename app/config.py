"""Configuration centrale, avec des valeurs sûres pour un lancement local."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


_PROJECT_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def _load_project_env(path: Path = _PROJECT_ENV_FILE) -> None:
    load_dotenv(dotenv_path=path, override=False)


_load_project_env()


@dataclass(frozen=True)
class Settings:
    host: str = os.getenv("APP_HOST", "127.0.0.1")
    port: int = int(os.getenv("APP_PORT", "8000"))
    docker_poll_interval_seconds: int = int(os.getenv("DOCKER_POLL_INTERVAL_SECONDS", "5"))
    static_dir: Path = Path(__file__).parent / "static"
    app_mode: str = os.getenv("APP_MODE", "real").strip().lower()
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./data/app.db")
    incident_dedup_window_seconds: int = int(os.getenv("INCIDENT_DEDUP_WINDOW_SECONDS", "30"))
    incident_retention_days: int = int(os.getenv("INCIDENT_RETENTION_DAYS", "14"))
    discord_webhook_url: str = field(default=os.getenv("DISCORD_WEBHOOK_URL", ""), repr=False)
    auth_username: str = field(default_factory=lambda: os.getenv("APP_AUTH_USERNAME", "dockwatch").strip())
    auth_password: str = field(default_factory=lambda: os.getenv("APP_AUTH_PASSWORD", ""), repr=False)

    @property
    def database_path(self) -> Path:
        """Resolve the supported local SQLite URL; reject other backends clearly."""
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            raise ValueError("DATABASE_URL doit être une URL SQLite sqlite:///…")
        path = Path(self.database_url[len(prefix):])
        return path if path.is_absolute() else Path.cwd() / path


settings = Settings()
