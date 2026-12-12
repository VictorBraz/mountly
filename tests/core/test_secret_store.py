import os
import unittest
import uuid

from mountly.core.secret_store import (
    ClientCredentials,
    KeyringUnavailable,
    LibsecretStore,
    MemoryStore,
    SecretKind,
    StoredCredentials,
    clear_all,
    load_client,
    load_credentials,
    save_client,
    save_token,
)


class MemoryStoreTest(unittest.TestCase):
    def test_get_set_delete(self):
        s = MemoryStore()
        self.assertIsNone(s.get(SecretKind.TOKEN))
        s.set(SecretKind.TOKEN, "t")
        self.assertEqual(s.get(SecretKind.TOKEN), "t")
        s.delete(SecretKind.TOKEN)
        s.delete(SecretKind.TOKEN)  # absent: no error
        self.assertIsNone(s.get(SecretKind.TOKEN))

    def test_load_credentials_needs_all_three(self):
        s = MemoryStore()
        self.assertIsNone(load_credentials(s))
        save_client(s, ClientCredentials("id.apps.googleusercontent.com", "sec"))
        self.assertIsNotNone(load_client(s))
        self.assertIsNone(load_credentials(s))
        save_token(s, "{}")
        creds = load_credentials(s)
        self.assertEqual(creds.client.client_id, "id.apps.googleusercontent.com")
        self.assertEqual(creds.token_json, "{}")
        for kind in SecretKind:
            partial = MemoryStore({k: "x" for k in SecretKind if k is not kind})
            self.assertIsNone(load_credentials(partial), kind)

    def test_clear_all(self):
        s = MemoryStore({k: "x" for k in SecretKind})
        clear_all(s)
        self.assertIsNone(load_client(s))
        self.assertIsNone(s.get(SecretKind.TOKEN))

    def test_repr_has_no_secret(self):
        c = ClientCredentials("id.apps.googleusercontent.com", "TOPSECRET")
        sc = StoredCredentials(c, "TOKENJSON")
        self.assertNotIn("TOPSECRET", repr(c))
        self.assertNotIn("TOPSECRET", repr(sc))
        self.assertNotIn("TOKENJSON", repr(sc))
        self.assertIn("id.apps.googleusercontent.com", repr(c))

    def test_kind_values(self):
        self.assertEqual([k.value for k in SecretKind], ["client_id", "client_secret", "rclone_token"])


class LibsecretAttrsTest(unittest.TestCase):
    def test_defaults_use_current_names(self):
        self.assertEqual(LibsecretStore()._attrs(SecretKind.TOKEN), {"app": "mountly", "kind": "rclone_token"})

    def test_overrides_reach_old_items(self):
        store = LibsecretStore(schema_name="old.schema", app_attr="old-app")
        self.assertEqual(store._attrs(SecretKind.TOKEN), {"app": "old-app", "kind": "rclone_token"})
        self.assertEqual(store._schema_name, "old.schema")


@unittest.skipUnless(os.environ.get("MOUNTLY_TEST_KEYRING") == "1", "set MOUNTLY_TEST_KEYRING=1 to use the real keyring")
class LibsecretStoreTest(unittest.TestCase):
    def test_round_trip(self):
        store = LibsecretStore(extra_attrs={"test": str(uuid.uuid4())})
        try:
            self.assertIsNone(store.get(SecretKind.CLIENT_ID))
            store.set(SecretKind.CLIENT_ID, "v1")
            self.assertEqual(store.get(SecretKind.CLIENT_ID), "v1")
            store.set(SecretKind.CLIENT_ID, "v2")
            self.assertEqual(store.get(SecretKind.CLIENT_ID), "v2")
        except KeyringUnavailable as exc:
            self.skipTest(f"keyring unavailable: {exc}")
        finally:
            try:
                clear_all(store)
            except KeyringUnavailable:
                pass
        self.assertIsNone(store.get(SecretKind.CLIENT_ID))


if __name__ == "__main__":
    unittest.main()
