"""Secure storage for saved agent-profile API credentials."""

from __future__ import annotations

import hashlib
import json

import keyring
from keyring.errors import KeyringError

_SERVICE_NAME = "DockWatch agent profiles"


class AgentProfileStoreError(RuntimeError):
    """Raised when the operating-system credential store is unavailable."""


class AgentProfileVault:
    def ensure_available(self) -> None:
        self._ensure_secure_backend()

    def _username(self, profile_name: str) -> str:
        digest = hashlib.sha256(profile_name.encode("utf-8")).hexdigest()
        return f"profile-{digest}"

    def _ensure_secure_backend(self) -> None:
        backend = keyring.get_keyring()
        backend_name = f"{backend.__class__.__module__}.{backend.__class__.__name__}".lower()
        if (
            getattr(backend, "priority", 0) <= 0
            or "fail" in backend_name
            or "plaintext" in backend_name
        ):
            raise AgentProfileStoreError(
                "Le trousseau sécurisé du système est indisponible; aucun profil n’a été enregistré."
            )

    def save(self, profile_name: str, keys: dict[str, str]) -> None:
        self._ensure_secure_backend()
        configured_keys = {value for value in keys.values() if value}
        if len(configured_keys) > 1:
            raise AgentProfileStoreError("Un profil DockWatch ne peut contenir qu’une seule clé OpenRouter.")
        shared_key = keys.get("openrouter") or next(iter(configured_keys), "")
        payload = json.dumps({"openrouter": shared_key}, ensure_ascii=False)
        try:
            keyring.set_password(_SERVICE_NAME, self._username(profile_name), payload)
        except KeyringError as error:
            raise AgentProfileStoreError(
                "Impossible d’enregistrer les clés dans le trousseau sécurisé du système."
            ) from error

    def load(self, profile_name: str) -> dict[str, str]:
        self._ensure_secure_backend()
        try:
            payload = keyring.get_password(_SERVICE_NAME, self._username(profile_name))
        except KeyringError as error:
            raise AgentProfileStoreError(
                "Impossible de lire les clés depuis le trousseau sécurisé du système."
            ) from error
        if payload is None:
            raise AgentProfileStoreError(
                "Les clés de ce profil sont absentes du trousseau sécurisé du système."
            )
        try:
            keys = json.loads(payload)
        except json.JSONDecodeError as error:
            raise AgentProfileStoreError("Les clés enregistrées pour ce profil sont illisibles.") from error
        if not isinstance(keys, dict):
            raise AgentProfileStoreError("Les clés enregistrées pour ce profil sont illisibles.")
        if "openrouter" in keys:
            shared_key = keys["openrouter"]
            if not isinstance(shared_key, str):
                raise AgentProfileStoreError("Les clés enregistrées pour ce profil sont illisibles.")
            return {
                "openrouter": shared_key,
                "coordinator": shared_key,
                "specialist": shared_key,
            }
        if not all(isinstance(keys.get(role, ""), str) for role in ("coordinator", "specialist")):
            raise AgentProfileStoreError("Les clés enregistrées pour ce profil sont illisibles.")
        coordinator_key = keys.get("coordinator", "")
        specialist_key = keys.get("specialist", "")
        legacy_keys = {key for key in (coordinator_key, specialist_key) if key}
        return {
            "openrouter": next(iter(legacy_keys), "") if len(legacy_keys) <= 1 else "",
            "coordinator": coordinator_key,
            "specialist": specialist_key,
        }

    def delete(self, profile_name: str) -> None:
        self._ensure_secure_backend()
        username = self._username(profile_name)
        try:
            if keyring.get_password(_SERVICE_NAME, username) is not None:
                keyring.delete_password(_SERVICE_NAME, username)
        except KeyringError as error:
            raise AgentProfileStoreError(
                "Impossible de supprimer les clés du trousseau sécurisé du système."
            ) from error
