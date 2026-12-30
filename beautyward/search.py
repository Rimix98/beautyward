"""Field-scoped, optionally fuzzy search over vault items.

Query syntax (whitespace separated tokens):

``github``              free text over name, username, folder, urls, notes, ...
``~gthb``               fuzzy (subsequence) free-text match
``-bank``               exclude matches
``user:octocat``        username contains "octocat"
``url:github.com``      any URL / host contains "github.com"
``folder:work``         folder name contains "work"
``name:git``            item name contains "git"
``notes:backup``        notes contain "backup"
``type:login``          login / note / card / identity
``has:totp``            has a 2FA secret (also ``has:2fa``)
``has:password``        has a password (also ``has:notes``, ``has:url``,
                        ``has:folder``, ``has:reprompt``, ``has:favorite``,
                        ``has:attachments``, ``has:fields``, ``has:history``
                        for archived previous passwords)
``is:favorite``         favorites (also ``is:reused``, ``is:weak``, ``is:old``,
                        ``is:no2fa``, ``is:http`` from the health report,
                        ``is:archived`` / ``is:archive`` and ``is:deleted``)
"""

from __future__ import annotations

import shlex
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import models as _models
from ._native import core as _core
from .models import Item

__all__ = [
    "Term",
    "Query",
    "parse_query",
    "fuzzy_match",
    "fuzzy_subsequence",
    "rank_items",
    "search_items",
    "build_index",
    "filter_items",
    "rank_with_index",
]

_FIELDS = {
    "user": "user",
    "username": "user",
    "url": "url",
    "uri": "url",
    "host": "url",
    "folder": "folder",
    "type": "type",
    "name": "name",
    "note": "notes",
    "notes": "notes",
    "has": "has",
    "is": "is",
}

_TYPE_ALIASES = {
    "login": "login",
    "logins": "login",
    "note": "secure note",
    "notes": "secure note",
    "secure note": "secure note",
    "securenote": "secure note",
    "card": "card",
    "cards": "card",
    "identity": "identity",
    "identities": "identity",
    "ident": "identity",
    "id": "identity",
}

_HEALTH_ALIASES = {
    "reused": "reused",
    "repeated": "reused",
    "weak": "weak",
    "old": "old",
    "no2fa": "no2fa",
    "missing2fa": "no2fa",
    "2fa": "no2fa",
    "http": "http",
    "insecure": "http",
}


@dataclass(frozen=True, slots=True)
class Term:
    field: str
    value: str
    negated: bool = False
    fuzzy: bool = False


@dataclass(frozen=True, slots=True)
class Query:
    terms: tuple[Term, ...] = field(default_factory=tuple)

    def __bool__(self) -> bool:
        return bool(self.terms)

    @property
    def highlight_tokens(self) -> tuple[str, ...]:
        """Values worth highlighting in the result table."""
        tokens: list[str] = []
        for term in self.terms:
            if term.negated:
                continue
            if term.field in ("text", "name", "user", "url", "folder", "type"):
                if term.value and term.value not in tokens:
                    tokens.append(term.value)
        return tuple(tokens)

    def matches(
        self, item: Item, health_ids: dict[str, set[str]] | None = None
    ) -> bool:
        for term in self.terms:
            matched = _match_term(item, term, health_ids or {})
            if term.negated:
                matched = not matched
            if not matched:
                return False
        return True


def parse_query(text: str) -> Query:
    text = (text or "").strip()
    if not text:
        return Query()
    try:
        raw_tokens = shlex.split(text, posix=True)
    except ValueError:
        raw_tokens = text.split()

    terms: list[Term] = []
    for raw in raw_tokens:
        token = raw.strip()
        if not token:
            continue
        negated = False
        if token.startswith("-") and len(token) > 1:
            negated = True
            token = token[1:]
        fuzzy = False
        if token.startswith("~") and len(token) > 1:
            fuzzy = True
            token = token[1:]

        field_name = "text"
        value = token
        if ":" in token:
            prefix, rest = token.split(":", 1)
            mapped = _FIELDS.get(prefix.casefold())
            if mapped and rest.strip():
                field_name = mapped
                value = rest.strip()
        value = value.casefold()
        if not value:
            continue
        terms.append(
            Term(
                field=field_name,
                value=value,
                negated=negated,
                fuzzy=fuzzy and field_name in ("text", "name", "user", "notes"),
            )
        )
    return Query(tuple(terms))


def _match_term(
    item: Item, term: Term, health_ids: dict[str, set[str]]
) -> bool:
    value = term.value
    field_name = term.field

    if field_name == "text":
        blob = item.search_blob()
        return fuzzy_subsequence(value, blob) if term.fuzzy else value in blob
    if field_name == "name":
        name = item.name.casefold()
        return fuzzy_subsequence(value, name) if term.fuzzy else value in name
    if field_name == "user":
        username = item.username.casefold()
        return (
            fuzzy_subsequence(value, username)
            if term.fuzzy
            else value in username
        )
    if field_name == "notes":
        notes = item.notes.casefold()
        return fuzzy_subsequence(value, notes) if term.fuzzy else value in notes
    if field_name == "url":
        if value in item.host.casefold():
            return True
        return any(value in uri.casefold() for uri in item.uris)
    if field_name == "folder":
        return value in item.folder.casefold() or value in (
            item.folder_id or ""
        ).casefold()
    if field_name == "type":
        wanted = _TYPE_ALIASES.get(value, value)
        return item.type.label.casefold() == wanted
    if field_name == "has":
        if value in ("totp", "2fa"):
            return bool(item.totp)
        if value in ("password", "pass"):
            return bool(item.password)
        if value == "notes":
            return bool(item.notes)
        if value == "reprompt":
            return item.reprompt
        if value == "folder":
            return bool(item.folder_id)
        if value in ("url", "uri"):
            return bool(item.uris)
        if value in ("favorite", "fav"):
            return item.favorite
        if value in ("attachment", "attachments"):
            return bool(item.attachments)
        if value in ("history", "passwordhistory", "archived-passwords"):
            return bool(item.password_history)
        if value == "fields":
            return bool(item.fields)
        return False
    if field_name == "is":
        if value in ("favorite", "fav"):
            return item.favorite
        if value in ("deleted", "trash", "trashed"):
            return item.is_deleted
        if value in ("archived", "archive", "archiveditem"):
            return item.is_archived
        if value in _TYPE_ALIASES:
            return item.type.label.casefold() == _TYPE_ALIASES[value]
        key = _HEALTH_ALIASES.get(value)
        if key is not None:
            return item.id in health_ids.get(key, set())
        return False
    return False


def fuzzy_subsequence(needle: str, haystack: str) -> bool:
    """True when all characters of *needle* occur in *haystack* in order."""
    if _core is not None:
        return _core.fuzzy_subsequence(needle, haystack)
    if not needle:
        return True
    iterator = iter(haystack)
    return all(char in iterator for char in needle)


def fuzzy_match(needle: str, haystack: str) -> int:
    """Return a match quality score (>0) for palette ranking; 0 = no match."""
    if _core is not None:
        return _core.fuzzy_match(needle, haystack)
    if not needle:
        return 1
    if needle in haystack:
        if haystack.startswith(needle):
            return 100
        return 60
    # subsequence match with a bonus for contiguous runs / early starts
    pos = -1
    score = 0
    run = 0
    for char in needle:
        found = haystack.find(char, pos + 1)
        if found < 0:
            return 0
        if pos >= 0 and found == pos + 1:
            run += 1
            score += 4 + run * 2
        else:
            run = 0
            score += 1
        pos = found
    return score


def _native_terms(query: Query) -> list[tuple[str, str, bool, bool]]:
    return [
        (term.field, term.value, term.negated, term.fuzzy)
        for term in query.terms
    ]


def build_index(items: Iterable[Item], health_ids: dict[str, set[str]] | None = None):
    """Build a native search index, or return ``None`` without Rust."""
    if _core is None:
        return None
    return _core.SearchIndex(list(items), health_ids or {})


# Small LRU of native indexes for the standalone helpers.  Keeping the item
# list and health dict alive with the entry prevents Python's id() reuse from
# aliasing a stale index; Item.reindex() bumps models._SEARCH_EPOCH.
_INDEX_CACHE: OrderedDict[
    tuple[Any, ...], tuple[Any, list[Item], dict[str, set[str]] | None]
] = OrderedDict()
_INDEX_CACHE_MAX = 4


def _health_refs(query: Query) -> tuple[str, ...]:
    """Health sets a query actually reads (for cheap cache invalidation)."""
    refs: list[str] = []
    for term in query.terms:
        if term.field != "is":
            continue
        key = _HEALTH_ALIASES.get(term.value)
        if key is not None and key not in refs:
            refs.append(key)
    return tuple(refs)


def _health_cache_key(
    health_ids: dict[str, set[str]] | None, refs: tuple[str, ...]
) -> tuple[tuple[str, frozenset[str]], ...]:
    if not health_ids or not refs:
        return ()
    # Snapshot only the sets the query references so in-place mutations are
    # detected without hashing the whole health index for every query.
    return tuple(
        (key, frozenset(health_ids.get(key) or ())) for key in refs
    )


def _index_cache_key(
    items: list[Item],
    health_ids: dict[str, set[str]] | None,
    refs: tuple[str, ...] = (),
) -> tuple[Any, ...]:
    return (
        _models._SEARCH_EPOCH,
        tuple(map(id, items)),
        _health_cache_key(health_ids, refs),
    )


def _cached_index(
    items: list[Item],
    health_ids: dict[str, set[str]] | None,
    refs: tuple[str, ...] = (),
):
    key = _index_cache_key(items, health_ids, refs)
    entry = _INDEX_CACHE.get(key)
    if entry is not None:
        _INDEX_CACHE.move_to_end(key)
        return entry[0]
    index = _core.SearchIndex(items, health_ids or {})
    _INDEX_CACHE[key] = (index, list(items), health_ids)
    while len(_INDEX_CACHE) > _INDEX_CACHE_MAX:
        _INDEX_CACHE.popitem(last=False)
    return index


def filter_items(index, items: list[Item], query: Query) -> list[Item]:
    """Filter *items* through a prebuilt native index, preserving order."""
    if not query or index is None:
        return list(items)
    return [items[i] for i in index.filter(_native_terms(query))]


def rank_with_index(index, items: list[Item], text: str) -> list[Item]:
    """Palette ranking through a prebuilt native index."""
    text = (text or "").strip()
    if not text or index is None:
        return []
    query = parse_query(text)
    if not query:
        return []
    needle = _simple_text_needle(query)
    if needle is not None:
        return [items[i] for i in index.rank_text(needle)]
    # Full query syntax (field scopes, negation, fuzzy, multiple terms):
    # filter with the same AND semantics as the main search, then sort.
    indices = index.sort_by_key(index.filter(_native_terms(query)))
    return [items[i] for i in indices]


def _simple_text_needle(query: Query) -> str | None:
    """Return the free-text needle when *query* is a single positive text term."""
    if len(query.terms) != 1:
        return None
    term = query.terms[0]
    if term.field != "text" or term.negated:
        return None
    # Match the historical palette behaviour for a bare "~" (empty needle
    # ranks everything by name) and repeated leading tildes.
    return term.value.lstrip("~")


def rank_items(
    items: Iterable[Item],
    text: str,
    health_ids: dict[str, set[str]] | None = None,
) -> list[Item]:
    """Filter + rank items for quick-launch (``Ctrl+P``)."""
    items = list(items)
    text = (text or "").strip()
    if not text:
        return []
    query = parse_query(text)
    if not query:
        return []
    if _core is not None:
        index = _cached_index(items, health_ids, _health_refs(query))
        return rank_with_index(index, items, text)
    needle = _simple_text_needle(query)
    if needle is None:
        # Field-scoped, negated, fuzzy or multi-term query: filter with the
        # full query semantics and sort by favorite/name like the main table.
        matched = [item for item in items if query.matches(item, health_ids)]
        return sorted(matched, key=lambda i: i.sort_key)
    scored: list[tuple[int, Item]] = []
    for item in items:
        name = item.name.casefold()
        blob = item.search_blob()
        score = 0
        if name.startswith(needle):
            score = 200
        elif needle in name:
            score = 150
        elif needle in blob:
            score = 100
        elif fuzzy_subsequence(needle, name):
            score = 80
        elif fuzzy_subsequence(needle, blob):
            score = 30
        if score:
            scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1].name.casefold()))
    return [item for _, item in scored]


def search_items(
    items: Iterable[Item],
    text: str,
    health_ids: dict[str, set[str]] | None = None,
) -> list[Item]:
    """Apply the full query syntax; used by the CLI and tests."""
    items = list(items)
    query = parse_query(text)
    if not query:
        return items
    if _core is not None:
        index = _cached_index(items, health_ids, _health_refs(query))
        return filter_items(index, items, query)
    return [item for item in items if query.matches(item, health_ids)]
