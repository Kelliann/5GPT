import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import main
from app.agent_profiles import AgentProfileStoreError, AgentProfileVault
from app.main import AgentProfileActivateInput, AgentConnectionInput, AgentProfileInput
from app.storage import Storage


class StorageSecurityTests(unittest.TestCase):
    def test_sqlite_data_directory_and_database_are_owner_only_on_posix(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX permissions are not available on this platform.")
        with tempfile.TemporaryDirectory() as temporary_directory:
            data_directory = Path(temporary_directory) / "data"
            database = data_directory / "app.db"
            Storage(database).initialize()

            self.assertEqual(stat.S_IMODE(data_directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)


class InMemoryVault:
    def __init__(self) -> None:
        self.profiles: dict[str, dict[str, str]] = {}

    def ensure_available(self) -> None:
        return None

    def save(self, profile_name: str, keys: dict[str, str]) -> None:
        shared_key = keys.get("openrouter", "")
        self.profiles[profile_name.casefold()] = {
            "openrouter": shared_key,
            "coordinator": shared_key,
            "specialist": shared_key,
        }

    def load(self, profile_name: str) -> dict[str, str]:
        try:
            return dict(self.profiles[profile_name.casefold()])
        except KeyError as error:
            raise AgentProfileStoreError("Missing test profile.") from error

    def delete(self, profile_name: str) -> None:
        self.profiles.pop(profile_name.casefold(), None)


class AgentProfileTests(unittest.TestCase):
    def test_profiles_keep_one_shared_key_out_of_sqlite_and_restore_both_agents(self) -> None:
        shared_key = "shared-openrouter-key-for-test-only"
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "profiles.db"
            storage = Storage(database)
            storage.initialize()
            vault = InMemoryVault()
            initial_connections = [
                {"provider": "openrouter", "model": "auto", "api_key": ""},
                {"provider": "openrouter", "model": "auto", "api_key": ""},
            ]
            with (
                patch.object(main, "storage", storage),
                patch.object(main, "agent_profile_vault", vault),
                patch.object(main, "agent_connections", initial_connections),
                patch.object(main, "active_agent_profile", None),
                patch.object(main, "agent_profile_load_error", None),
            ):
                saved = main.save_agent_profile(AgentProfileInput(
                    name="Deux OpenRouter",
                    coordinator=AgentConnectionInput(
                        provider="openrouter", model="model-a", api_key=shared_key
                    ),
                    specialist=AgentConnectionInput(
                        provider="openrouter", model="model-b", api_key=shared_key
                    ),
                ))
                self.assertEqual(saved["active_profile"], "Deux OpenRouter")
                self.assertTrue(saved["coordinator"]["key_configured"])
                self.assertTrue(saved["specialist"]["key_configured"])
                self.assertTrue(saved["shared_key_configured"])
                self.assertNotIn(shared_key, repr(saved))

                profile = storage.get_agent_profile("Deux OpenRouter")
                self.assertEqual(profile["coordinator"]["model"], "model-a")
                self.assertEqual(profile["specialist"]["model"], "model-b")
                database_bytes = database.read_bytes()
                self.assertNotIn(shared_key.encode(), database_bytes)
                self.assertNotIn(shared_key, repr(main.get_agent_profiles()))

                main.agent_connections[:] = [
                    {"provider": "anthropic", "model": "auto", "api_key": ""},
                    {"provider": "anthropic", "model": "auto", "api_key": ""},
                ]
                main._load_active_agent_profile()
                self.assertEqual(main.agent_connections[0]["api_key"], shared_key)
                self.assertEqual(main.agent_connections[1]["api_key"], shared_key)
                activated = main.activate_agent_profile(AgentProfileActivateInput(name="Deux OpenRouter"))
                self.assertEqual(main.agent_connections[0]["api_key"], shared_key)
                self.assertEqual(main.agent_connections[1]["api_key"], shared_key)
                self.assertEqual(activated["active_profile"], "Deux OpenRouter")

                main.save_agent_profile(AgentProfileInput(
                    name="Deux OpenRouter",
                    coordinator=AgentConnectionInput(provider="openrouter", model="model-a"),
                    specialist=AgentConnectionInput(provider="openrouter", model="model-b"),
                ))
                self.assertEqual(vault.load("Deux OpenRouter")["openrouter"], shared_key)

                main.delete_agent_profile("Deux OpenRouter")
                self.assertIsNone(storage.get_agent_profile("Deux OpenRouter"))
                self.assertNotIn("Deux OpenRouter".casefold(), vault.profiles)
                self.assertEqual(main.agent_connections[0]["api_key"], "")
                self.assertEqual(main.agent_connections[1]["api_key"], "")

    def test_profile_vault_stores_one_key_and_reads_legacy_role_keys(self) -> None:
        class SecureBackend:
            priority = 1

        stored: dict[tuple[str, str], str] = {}
        vault = AgentProfileVault()
        service_name = "DockWatch agent profiles"
        username = vault._username("Shared")
        with (
            patch("app.agent_profiles.keyring.get_keyring", return_value=SecureBackend()),
            patch("app.agent_profiles.keyring.set_password", side_effect=lambda service, user, value: stored.__setitem__((service, user), value)),
            patch("app.agent_profiles.keyring.get_password", side_effect=lambda service, user: stored.get((service, user))),
        ):
            vault.save("Shared", {"openrouter": "test-key"})
            self.assertEqual(json.loads(stored[(service_name, username)]), {"openrouter": "test-key"})
            self.assertEqual(vault.load("Shared")["coordinator"], "test-key")
            self.assertEqual(vault.load("Shared")["specialist"], "test-key")

            stored[(service_name, username)] = json.dumps({
                "coordinator": "legacy-shared-key",
                "specialist": "legacy-shared-key",
            })
            self.assertEqual(vault.load("Shared")["openrouter"], "legacy-shared-key")

    def test_profile_vault_rejects_an_insecure_backend(self) -> None:
        class InsecureBackend:
            priority = 0

        with patch("app.agent_profiles.keyring.get_keyring", return_value=InsecureBackend()):
            with self.assertRaises(AgentProfileStoreError):
                AgentProfileVault().ensure_available()
