"""Data model for Bitwarden vault items.

The raw JSON emitted by ``bw list items`` is translated into small, easy to
render dataclasses here.  Everything the UI needs (labels, colours, searchable
text) is derived in this module so the widgets stay dumb.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Iterable

from .themes import c

__all__ = ["ItemType", "Folder", "Field", "Item", "parse_folders", "parse_items"]

# Bumped whenever an Item's searchable fields are re-indexed.  The standalone
# search cache uses it as a cheap invalidation token.
_SEARCH_EPOCH = 0


class ItemType(IntEnum):
    """Bitwarden cipher types (``type`` column of the items table)."""

    LOGIN = 1
    NOTE = 2
    CARD = 3
    IDENTITY = 4

    @property
    def label(self) -> str:
        return {
            ItemType.LOGIN: "login",
            ItemType.NOTE: "secure note",
            ItemType.CARD: "card",
            ItemType.IDENTITY: "identity",
        }[self]

    @property
    def short(self) -> str:
        return {
            ItemType.LOGIN: "LOGIN",
            ItemType.NOTE: "NOTE",
            ItemType.CARD: "CARD",
            ItemType.IDENTITY: "IDENT",
        }[self]

    @property
    def color(self) -> str:
        """Hex colour used for the type badge."""
        return {
            ItemType.LOGIN: c("#7aa2f7"),  # blue
            ItemType.NOTE: c("#e0af68"),  # orange
            ItemType.CARD: c("#bb9af7"),  # magenta
            ItemType.IDENTITY: c("#7dcfff"),  # cyan
        }[self]

    @property
    def icon(self) -> str:
        """Single column friendly glyph used in the detail view."""
        return {
            ItemType.LOGIN: "→",
            ItemType.NOTE: "✎",
            ItemType.CARD: "▣",
            ItemType.IDENTITY: "◎",
        }[self]


@dataclass(slots=True)
class Folder:
    id: str
    name: str

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "Folder":
        return cls(
            id=str(raw.get("id") or ""),
            name=str(raw.get("name") or "unnamed"),
        )


@dataclass(slots=True)
class Field:
    """A custom field attached to an item."""

    name: str
    value: str
    kind: str = "text"  # text | hidden | boolean

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "Field":
        raw_type = raw.get("type", 0)
        try:
            kind = {0: "text", 1: "hidden", 2: "boolean"}.get(raw_type, "text")
        except TypeError:  # unhashable type in malformed vault data
            kind = "text"
        return cls(
            name=str(raw.get("name") or ""),
            value="" if raw.get("value") is None else str(raw["value"]),
            kind=kind,
        )


def _host(uri: str) -> str:
    """Reduce an uri to something pleasant to display."""
    uri = (uri or "").strip()
    if not uri:
        return ""
    for prefix in ("https://", "http://", "ftp://", "androidapp://", "iosapp://"):
        if uri.startswith(prefix):
            uri = uri[len(prefix):]
            break
    return uri.rstrip("/")


@dataclass(slots=True)
class Item:
    id: str
    name: str
    type: ItemType
    favorite: bool = False
    folder_id: str | None = None
    folder: str = ""
    notes: str = ""
    # login
    username: str = ""
    password: str = field(default="", repr=False)
    totp: str = field(default="", repr=False)
    uris: list[str] = field(default_factory=list)
    # card / identity payloads
    card: dict[str, Any] = field(default_factory=dict)
    identity: dict[str, Any] = field(default_factory=dict)
    fields: list[Field] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    # archived previous passwords kept by Bitwarden (never included in repr)
    password_history: list[dict[str, str]] = field(
        default_factory=list, repr=False
    )
    # meta
    collection_ids: list[str] = field(default_factory=list)
    reprompt: bool = False
    creation_date: str = ""
    revision_date: str = ""
    deleted_date: str = ""
    archived_date: str = ""
    # cached lower-cased haystack used by the search box (see search_blob)
    _search_blob: str | None = field(default=None, init=False, repr=False, compare=False)
    # cached native-search tuple and change counter (invalidated by reindex)
    _native_fields: tuple | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _native_health: tuple | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _search_version: int = field(
        default=0, init=False, repr=False, compare=False
    )

    # ---------------------------------------------------------------- helpers
    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "Item":
        try:
            item_type = ItemType(int(raw.get("type", 1)))
        except (TypeError, ValueError):  # unknown / malformed type
            item_type = ItemType.LOGIN

        login = raw.get("login")
        if not isinstance(login, dict):
            login = {}
        raw_uris = login.get("uris")
        uris: list[str] = []
        if isinstance(raw_uris, (list, tuple)):
            for entry in raw_uris:
                if isinstance(entry, dict):
                    uri = entry.get("uri")
                    if uri:
                        uris.append(str(uri))
        card = raw.get("card")
        if not isinstance(card, dict):
            card = {}
        identity = raw.get("identity")
        if not isinstance(identity, dict):
            identity = {}
        notes_raw = raw.get("notes")
        notes = "" if notes_raw is None else str(notes_raw)
        password_history: list[dict[str, str]] = []
        history_raw = raw.get("passwordHistory")
        if not isinstance(history_raw, (list, tuple)):
            history_raw = []
        for entry in history_raw:
            if not isinstance(entry, dict):
                continue
            old_password = entry.get("password")
            if not old_password:
                continue
            password_history.append(
                {
                    "password": str(old_password),
                    "lastUsedDate": str(entry.get("lastUsedDate") or ""),
                }
            )

        def _text(value: Any) -> str:
            return "" if value is None else str(value)

        raw_fields = raw.get("fields")
        fields = (
            [Field.from_raw(f) for f in raw_fields if isinstance(f, dict)]
            if isinstance(raw_fields, (list, tuple))
            else []
        )
        raw_attachments = raw.get("attachments")
        attachments = (
            [a for a in raw_attachments if isinstance(a, dict)]
            if isinstance(raw_attachments, (list, tuple))
            else []
        )
        raw_collections = raw.get("collectionIds")
        collection_ids = (
            [str(c) for c in raw_collections if c is not None]
            if isinstance(raw_collections, (list, tuple))
            else []
        )
        folder_id_raw = raw.get("folderId")
        folder_id = str(folder_id_raw) if folder_id_raw else None

        return cls(
            id=str(raw.get("id") or ""),
            name=str(raw.get("name") or "(unnamed)"),
            type=item_type,
            favorite=bool(raw.get("favorite", False)),
            folder_id=folder_id,
            notes=notes,
            username=_text(login.get("username")),
            password=_text(login.get("password")),
            totp=_text(login.get("totp")),
            uris=uris,
            card=card,
            identity=identity,
            fields=fields,
            attachments=attachments,
            password_history=password_history,
            collection_ids=collection_ids,
            reprompt=bool(raw.get("reprompt", 0)),
            creation_date=_text(raw.get("creationDate")),
            revision_date=_text(raw.get("revisionDate")),
            deleted_date=_text(raw.get("deletedDate")),
            archived_date=_text(raw.get("archivedDate")),
        )

    # ------------------------------------------------------------- properties
    @property
    def is_deleted(self) -> bool:
        return bool(self.deleted_date)

    @property
    def is_archived(self) -> bool:
        return bool(self.archived_date)

    @property
    def primary_uri(self) -> str:
        return self.uris[0] if self.uris else ""

    @property
    def host(self) -> str:
        return _host(self.primary_uri)

    @property
    def host_list(self) -> str:
        hosts = [_host(u) for u in self.uris]
        hosts = [h for h in hosts if h]
        if not hosts:
            return ""
        return hosts[0] if len(hosts) == 1 else f"{hosts[0]} +{len(hosts) - 1}"

    @property
    def card_summary(self) -> str:
        number = str(self.card.get("number") or "")
        last4 = number[-4:] if len(number) >= 4 else number
        brand = str(self.card.get("brand") or "").strip()
        head = brand or "card"
        return f"{head} •••• {last4}" if last4 else head

    @property
    def identity_summary(self) -> str:
        parts = [
            str(self.identity.get(k) or "").strip()
            for k in ("firstName", "lastName")
        ]
        full = " ".join(p for p in parts if p)
        email = str(self.identity.get("email") or "").strip()
        if email:
            return f"{full} <{email}>" if full else email
        return full or str(self.identity.get("company") or "")

    @property
    def note_headline(self) -> str:
        for line in self.notes.splitlines():
            line = line.strip()
            if line:
                return line
        return ""

    @property
    def detail(self) -> str:
        """Secondary column - the most useful fact about the item."""
        if self.type is ItemType.LOGIN:
            return self.username or self.host
        if self.type is ItemType.CARD:
            return self.card_summary
        if self.type is ItemType.IDENTITY:
            return self.identity_summary
        return self.note_headline

    @property
    def sub_detail(self) -> str:
        """Third column - url / company / note preview."""
        if self.type is ItemType.LOGIN:
            return self.host_list
        if self.type is ItemType.CARD:
            return str(self.card.get("cardholderName") or "")
        if self.type is ItemType.IDENTITY:
            return str(self.identity.get("company") or "") or str(
                self.identity.get("address1") or ""
            )
        lines = [ln.strip() for ln in self.notes.splitlines() if ln.strip()]
        return lines[1] if len(lines) > 1 else ""

    @property
    def sort_key(self) -> tuple:
        return (not self.favorite, self.name.casefold())

    def reindex(self) -> None:
        """Recompute the cached search text after a field was changed."""
        chunks: Iterable[str] = (
            self.name,
            self.type.label,
            self.folder,
            self.username,
            self.host,
            self.notes,
            self.card_summary,
            self.identity_summary,
            " ".join(self.uris),
            " ".join(f"{f.name} {f.value}" for f in self.fields),
        )
        self._search_blob = " ".join(c for c in chunks if c).casefold()
        self._native_fields = None
        self._native_health = None
        self._search_version += 1
        global _SEARCH_EPOCH
        _SEARCH_EPOCH += 1

    def search_blob(self) -> str:
        """Everything that should be matched by the search box (cached)."""
        if self._search_blob is None:
            self.reindex()
        return self._search_blob or ""

    def native_fields(self) -> tuple:
        """Pre-folded fields consumed by the Rust ``SearchIndex``.

        Kept in sync with :meth:`reindex`; call ``reindex()`` after mutating
        any searchable attribute.
        """
        cached = self._native_fields
        if cached is not None:
            return cached
        flags = (
            (1 if self.favorite else 0)
            | (2 if self.totp else 0)
            | (4 if self.password else 0)
            | (8 if self.notes else 0)
            | (16 if self.reprompt else 0)
            | (32 if self.folder_id else 0)
            | (64 if self.uris else 0)
            | (128 if self.attachments else 0)
            | (256 if self.password_history else 0)
            | (512 if self.fields else 0)
            | (1024 if self.deleted_date else 0)
            | (2048 if self.archived_date else 0)
        )
        cached = (
            self.id,
            self.name.casefold(),
            self.type.label.casefold(),
            self.username.casefold(),
            self.folder.casefold(),
            (self.folder_id or "").casefold(),
            self.notes.casefold(),
            tuple(uri.casefold() for uri in self.uris),
            self.host.casefold(),
            self.search_blob(),
            flags,
        )
        self._native_fields = cached
        return cached

    def native_health_fields(self) -> tuple:
        """Minimal tuple consumed by the Rust health analyser."""
        cached = self._native_health
        if cached is None:
            cached = (
                self.password,
                bool(self.totp),
                self.revision_date,
                tuple(self.uris),
            )
            self._native_health = cached
        return cached


def parse_items(raw_items: Iterable[dict[str, Any]], folders: Iterable[Folder] | None = None) -> list[Item]:
    folder_map = {f.id: f.name for f in folders or []}
    items: list[Item] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = Item.from_raw(raw)
        item.folder = folder_map.get(item.folder_id or "", "")
        item.reindex()
        items.append(item)
    return items


def parse_folders(raw_folders: Iterable[dict[str, Any]]) -> list[Folder]:
    return [Folder.from_raw(f) for f in raw_folders if isinstance(f, dict)]
