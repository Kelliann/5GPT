import os
import secrets
import sys
from pathlib import Path


def _load_or_create_password() -> str:
    configured = os.environ.get("APP_AUTH_PASSWORD", "")
    if configured:
        return configured

    password_path = Path(os.environ.get("APP_AUTH_PASSWORD_FILE", "/data/.app_auth_password"))
    password_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        descriptor = os.open(password_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        password = password_path.read_text(encoding="utf-8").strip()
        if len(password) < 16:
            raise RuntimeError(
                f"Le fichier {password_path} existe mais ne contient pas un mot de passe valide. "
                "Supprimez uniquement ce fichier pour en générer un nouveau."
            )
        return password

    password = secrets.token_urlsafe(32)
    with os.fdopen(descriptor, "w", encoding="utf-8") as password_file:
        password_file.write(password + "\n")

    username = os.environ.get("APP_AUTH_USERNAME", "dockwatch")
    print(
        "DockWatch: identifiants initiaux (mot de passe affiché une seule fois).\n"
        f"Utilisateur : {username}\n"
        f"Mot de passe : {password}\n"
        "Conservez-le en lieu sûr; il est persisté dans le volume data/.",
        flush=True,
    )
    return password


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Une commande de démarrage est requise.")

    os.environ["APP_AUTH_PASSWORD"] = _load_or_create_password()
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
