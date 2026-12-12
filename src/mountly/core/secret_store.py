"""Secret storage in the login keyring (libsecret). The only module that imports gi."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from .constants import KEYRING_APP_ATTR, KEYRING_SCHEMA


class SecretKind(StrEnum):
    CLIENT_ID = "client_id"
    CLIENT_SECRET = "client_secret"
    TOKEN = "rclone_token"


_LABELS = {
    SecretKind.CLIENT_ID: "Mountly OAuth client ID",
    SecretKind.CLIENT_SECRET: "Mountly OAuth client secret",
    SecretKind.TOKEN: "Mountly Google token",
}


class KeyringUnavailable(Exception):
    """No Secret Service, D-Bus error, or default collection locked."""


class SecretStore(Protocol):
    def get(self, kind: SecretKind) -> str | None: ...
    def set(self, kind: SecretKind, value: str) -> None: ...
    def delete(self, kind: SecretKind) -> None: ...


class MemoryStore:
    def __init__(self, initial: Mapping[SecretKind, str] | None = None):
        self._data: dict[SecretKind, str] = dict(initial or {})

    def get(self, kind: SecretKind) -> str | None:
        return self._data.get(kind)

    def set(self, kind: SecretKind, value: str) -> None:
        self._data[kind] = value

    def delete(self, kind: SecretKind) -> None:
        self._data.pop(kind, None)


class LibsecretStore:
    def __init__(
        self,
        extra_attrs: Mapping[str, str] | None = None,
        *,
        schema_name: str = KEYRING_SCHEMA,
        app_attr: str = KEYRING_APP_ATTR,
    ):
        # schema_name/app_attr are overridden only to reach the keyring items of the pre-rename install.
        self._extra = dict(extra_attrs or {})
        self._schema_name = schema_name
        self._app_attr = app_attr
        self._ctx: tuple | None = None

    def _libs(self) -> tuple:
        if self._ctx is None:
            try:
                import gi

                gi.require_version("Secret", "1")
                from gi.repository import GLib, Secret
            except (ImportError, ValueError) as exc:
                raise KeyringUnavailable("libsecret (gi.repository.Secret) is not available.") from exc
            attrs = {"app": Secret.SchemaAttributeType.STRING, "kind": Secret.SchemaAttributeType.STRING}
            for key in self._extra:
                attrs[key] = Secret.SchemaAttributeType.STRING
            schema = Secret.Schema.new(self._schema_name, Secret.SchemaFlags.NONE, attrs)
            self._ctx = (Secret, GLib, schema)
        return self._ctx

    def _attrs(self, kind: SecretKind) -> dict[str, str]:
        return {"app": self._app_attr, "kind": str(kind), **self._extra}

    def get(self, kind: SecretKind) -> str | None:
        Secret, GLib, schema = self._libs()
        try:
            value = Secret.password_lookup_sync(schema, self._attrs(kind), None)
            if value is not None:
                return value
            service = Secret.Service.get_sync(Secret.ServiceFlags.NONE, None)
            collection = Secret.Collection.for_alias_sync(
                service, Secret.COLLECTION_DEFAULT, Secret.CollectionFlags.NONE, None
            )
            if collection is not None and collection.get_locked():
                raise KeyringUnavailable("The login keyring is locked.")
            return None
        except GLib.Error as exc:
            raise KeyringUnavailable("The keyring could not be reached.") from exc

    def set(self, kind: SecretKind, value: str) -> None:
        Secret, GLib, schema = self._libs()
        try:
            ok = Secret.password_store_sync(
                schema, self._attrs(kind), Secret.COLLECTION_DEFAULT, _LABELS[kind], value, None
            )
        except GLib.Error as exc:
            raise KeyringUnavailable("The keyring could not be reached.") from exc
        if not ok:
            raise KeyringUnavailable("The keyring refused to store the secret.")

    def delete(self, kind: SecretKind) -> None:
        Secret, GLib, schema = self._libs()
        try:
            Secret.password_clear_sync(schema, self._attrs(kind), None)
        except GLib.Error as exc:
            raise KeyringUnavailable("The keyring could not be reached.") from exc


@dataclass(frozen=True)
class ClientCredentials:
    client_id: str
    client_secret: str = field(repr=False)


@dataclass(frozen=True)
class StoredCredentials:
    client: ClientCredentials
    token_json: str = field(repr=False)


def load_client(store: SecretStore) -> ClientCredentials | None:
    client_id = store.get(SecretKind.CLIENT_ID)
    client_secret = store.get(SecretKind.CLIENT_SECRET)
    if not client_id or not client_secret:
        return None
    return ClientCredentials(client_id, client_secret)


def load_credentials(store: SecretStore) -> StoredCredentials | None:
    client = load_client(store)
    if client is None:
        return None
    token = store.get(SecretKind.TOKEN)
    if not token:
        return None
    return StoredCredentials(client, token)


def save_client(store: SecretStore, client: ClientCredentials) -> None:
    store.set(SecretKind.CLIENT_ID, client.client_id)
    store.set(SecretKind.CLIENT_SECRET, client.client_secret)


def save_token(store: SecretStore, token_json: str) -> None:
    store.set(SecretKind.TOKEN, token_json)


def clear_all(store: SecretStore) -> None:
    for kind in SecretKind:
        store.delete(kind)
