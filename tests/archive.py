"""Tests for the premium archive feature and fast unlock/archive paths.

Run with:  .venv/bin/python tests/archive.py
"""

from __future__ import annotations

import asyncio
import time

from beautyward.app import BeautyWard
from beautyward.models import Item
from beautyward.screens import ErrorScreen, ItemScreen, UnlockScreen
from beautyward.search import parse_query
from beautyward.vault import (
    BwArchiveUnavailable,
    BwError,
    BwPremiumRequired,
    ServeClient,
    VaultStatus,
    _translate_archive_error,
)


async def wait_for(pilot, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await pilot.pause(0.05)
    return predicate()


# ------------------------------------------------------------ pure modules
def test_error_translation() -> None:
    for message in (
        "Premium status is required to perform this operation.",
        "This operation requires a premium account.",
        "Premium subscription required",
        "Upgrade to premium to archive items.",
    ):
        assert isinstance(
            _translate_archive_error(BwError(message)), BwPremiumRequired
        ), message
    for message in (
        "Unknown option --archived",
        "Invalid command archive",
        "This CLI does not support archiving",
    ):
        assert isinstance(
            _translate_archive_error(BwError(message)), BwArchiveUnavailable
        ), message
    assert isinstance(
        _translate_archive_error(
            BwError("bw serve POST /archive/item/x failed (404)"), serve=True
        ),
        BwArchiveUnavailable,
    )
    raw = BwError("some unrelated failure")
    assert _translate_archive_error(raw) is raw
    print("archive errors OK")


def test_password_history_model() -> None:
    raw = {
        "id": "1",
        "type": 1,
        "name": "Mail",
        "login": {"username": "me", "password": "new-password"},
        "passwordHistory": [
            {"password": "old-password", "lastUsedDate": "2025-01-01T00:00:00Z"},
            {"password": None, "lastUsedDate": "2024-01-01T00:00:00Z"},
            "invalid",
        ],
    }
    item = Item.from_raw(raw)
    assert item.password_history == [
        {"password": "old-password", "lastUsedDate": "2025-01-01T00:00:00Z"}
    ]
    assert "old-password" not in repr(item)
    assert parse_query("has:history").matches(item, {})
    assert not parse_query("has:history").matches(Item.from_raw({"id": "2"}), {})

    base = {
        "id": "1",
        "type": 1,
        "name": "Mail",
        "login": {"username": "me", "password": "old-password"},
        "revisionDate": "2025-01-01T00:00:00Z",
    }
    updated = BeautyWard._raw_from_payload(
        {
            "type": "login",
            "name": "Mail",
            "username": "me",
            "password": "new-password",
        },
        base,
        now="2026-01-01T00:00:00Z",
        item_id="1",
    )
    assert updated["login"]["password"] == "new-password"
    assert updated["passwordHistory"] == [
        {
            "lastUsedDate": "2026-01-01T00:00:00Z",
            "password": "old-password",
        }
    ]
    # unchanged password must not create a duplicate history entry
    again = BeautyWard._raw_from_payload(
        {
            "type": "login",
            "name": "Mail",
            "username": "me",
            "password": "new-password",
        },
        updated,
        now="2026-01-02T00:00:00Z",
        item_id="1",
    )
    assert len(again["passwordHistory"]) == 1
    print("password history OK")


# ------------------------------------------------------------------- UI
async def test_demo_archive_and_history() -> None:
    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        assert len(app.archive_items) == 2
        assert app._archive_loaded and app._archive_available
        assert app._counts()["archive"] == 2

        app.set_filter("archive")
        await pilot.pause(0.2)
        assert app.query_one("#items").row_count == 2
        app.set_filter("all")
        await pilot.pause(0.1)

        github = next(i for i in app.items if i.name == "GitHub")
        assert len(github.password_history) == 2
        assert parse_query("has:history").matches(github, {})

        # masked by default, revealed after pressing r
        app.open_item_by_id(github.id)
        await pilot.pause(0.2)
        screen = app.screen
        assert isinstance(screen, ItemScreen)
        masked = str(screen.query_one("#item-body-content").render())
        assert github.password_history[0]["password"] not in masked
        assert "2 archived passwords" in masked
        await pilot.press("r")
        await pilot.pause(0.15)
        revealed = str(screen.query_one("#item-body-content").render())
        assert github.password_history[0]["password"] in revealed
        await pilot.press("escape")
        await pilot.pause(0.15)

        # archive and unarchive in the demo vault
        jira = next(i for i in app.items if i.name == "Jira")
        app._selected_id = jira.id
        app._apply()
        await pilot.pause(0.05)
        await pilot.press("b")
        await pilot.pause(0.2)
        assert all(i.name != "Jira" for i in app.items)
        assert len(app.archive_items) == 3
        assert any(i.name == "Jira" for i in app.archive_items)

        app.set_filter("archive")
        await pilot.pause(0.15)
        jira_archived = next(i for i in app.archive_items if i.name == "Jira")
        assert jira_archived.is_archived
        app._selected_id = jira_archived.id
        app._apply()
        await pilot.pause(0.05)
        await pilot.press("u")
        await pilot.pause(0.2)
        assert any(i.name == "Jira" for i in app.items)
        assert len(app.archive_items) == 2
    print("demo archive/history OK")


class _SlowArchiveClient:
    def __init__(self) -> None:
        self.archive_calls = 0
        self.items = [
            {
                "id": "a",
                "type": 1,
                "name": "Alpha",
                "favorite": False,
                "folderId": None,
                "revisionDate": "2026-01-01T00:00:00Z",
                "login": {"username": "u", "password": "p", "uris": [], "totp": None},
                "fields": [],
                "notes": "",
                "collectionIds": [],
                "reprompt": 0,
            }
        ]
        self.archived = [
            {
                "id": "ar",
                "type": 1,
                "name": "Old",
                "favorite": False,
                "folderId": None,
                "revisionDate": "2025-01-01T00:00:00Z",
                "archivedDate": "2025-02-01T00:00:00Z",
                "login": {"username": "old", "password": "op", "uris": [], "totp": None},
                "fields": [],
                "notes": "",
                "collectionIds": [],
                "reprompt": 0,
            }
        ]

    def status(self) -> VaultStatus:
        return VaultStatus(state="unlocked", email="a@b.c")

    def quick_state(self) -> str:
        return "unlocked"

    def quick_email(self) -> str:
        return "a@b.c"

    def list_items(self, session, trash=False, archived=False):
        if archived:
            self.archive_calls += 1
            time.sleep(0.8)
            return list(self.archived)
        return list(self.items)

    def list_folders(self, session):
        return []

    def fetch_vault(self, session, *, trash=False, include_status=False):
        return list(self.items), [], None

    def sync(self, session):
        pass


async def test_archive_loads_in_background() -> None:
    client = _SlowArchiveClient()
    app = BeautyWard(session="token", sync_interval=0)
    app.client = client
    started = time.monotonic()
    async with app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(pilot, lambda: app._vault_ready, 0.5)
        elapsed = time.monotonic() - started
        assert elapsed < 0.6, elapsed
        assert len(app.items) == 1
        assert not app._archive_loaded
        assert app._counts()["archive"] == -1
        assert await wait_for(
            pilot,
            lambda: app._archive_loaded and len(app.archive_items) == 1,
            3.0,
        )
        assert app.archive_items[0].name == "Old"
        assert client.archive_calls == 1
        app.set_filter("archive")
        await pilot.pause(0.2)
        assert app.query_one("#items").row_count == 1
    print("lazy archive load OK")


class _UnauthClient:
    def quick_state(self) -> str:
        return "unauthenticated"

    def quick_email(self) -> str:
        return ""

    def status(self) -> VaultStatus:
        return VaultStatus(state="unauthenticated")


async def test_unauthenticated_replaces_early_prompt() -> None:
    app = BeautyWard(sync_interval=0)
    app.client = _UnauthClient()
    async with app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(
            pilot, lambda: isinstance(app.screen, ErrorScreen), 1.5
        )
        assert len(app.screen_stack) == 2, [
            type(s).__name__ for s in app.screen_stack
        ]
    print("early unlock error replacement OK")


class _SlowProbeClient:
    def quick_state(self) -> str:
        time.sleep(0.6)
        return "locked"

    def quick_email(self) -> str:
        return "me@example.com"

    def unlock(self, password: str) -> str:
        return "session"

    def status(self) -> VaultStatus:
        return VaultStatus(state="locked")


async def test_early_unlock_prompt() -> None:
    app = BeautyWard(sync_interval=0)
    app.client = _SlowProbeClient()
    async with app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(
            pilot, lambda: isinstance(app.screen, UnlockScreen), 0.3
        ), type(app.screen).__name__
        assert app.email == "me@example.com"
        await pilot.pause(0.8)
        assert isinstance(app.screen, UnlockScreen)
        assert len(app.screen_stack) == 2
    print("early unlock prompt OK")


def test_serve_archive_fallbacks() -> None:
    calls: list[tuple[str, str]] = []

    class FakeServe(ServeClient):
        def __init__(self) -> None:  # noqa: D107 - bypass client init
            self.timeout = 1.0
            self.forced_ipv4 = False

        def _http(self, method, path, params=None, body=None):
            calls.append((method, path))
            if method == "POST" and path.startswith("/archive/"):
                raise BwError(f"bw serve {method} {path} failed (404)")
            if method == "POST" and path.startswith("/unarchive/"):
                return {}
            if method == "POST" and path.startswith("/restore/"):
                raise BwError(f"bw serve {method} {path} failed (404)")
            return {}

    serve = FakeServe()
    serve.archive_item("id-1", "session")
    assert ("POST", "/archive/item/id-1") in calls
    assert ("PUT", "/archive/item/id-1") in calls
    calls.clear()
    serve.unarchive_item("id-1", "session")
    assert ("POST", "/restore/item/id-1") in calls
    assert ("POST", "/unarchive/item/id-1") in calls
    print("serve archive fallbacks OK")


async def main() -> None:
    test_error_translation()
    test_password_history_model()
    test_serve_archive_fallbacks()
    await test_demo_archive_and_history()
    await test_archive_loads_in_background()
    await test_early_unlock_prompt()
    await test_unauthenticated_replaces_early_prompt()


if __name__ == "__main__":
    asyncio.run(main())
    print("ARCHIVE OK")
