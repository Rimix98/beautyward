"""Feature tests for auto-sync, mouse support and search/render caching.

Run with:  .venv/bin/python tests/features.py
"""

from __future__ import annotations

import asyncio
import time

from beautyward.models import parse_folders, parse_items
from beautyward.vault import BwClient, BwNetworkError, VaultStatus


def raw_item(item_id: str, name: str, rev: str = "2026-01-01T00:00:00.000Z") -> dict:
    return {
        "id": item_id,
        "type": 1,
        "name": name,
        "favorite": False,
        "folderId": None,
        "revisionDate": rev,
        "creationDate": rev,
        "login": {
            "username": "user",
            "password": "pass",
            "totp": None,
            "uris": [{"uri": "https://example.com"}],
        },
        "fields": [],
        "notes": "",
        "collectionIds": [],
        "reprompt": 0,
    }


class FakeSyncClient:
    def __init__(self) -> None:
        self.sync_calls = 0
        self.fetch_calls = 0
        self.fail_sync: Exception | None = None
        self.items = [raw_item("a", "Alpha")]
        self.folders: list[dict] = []

    def status(self) -> VaultStatus:
        return VaultStatus(
            state="unlocked",
            email="me@example.com",
            last_sync="2026-01-01T00:00:00Z",
        )

    def list_items(self, session: str, trash: bool = False) -> list[dict]:
        return list(self.items)

    def list_folders(self, session: str) -> list[dict]:
        return list(self.folders)

    def fetch_vault(
        self, session: str, *, trash: bool = False, include_status: bool = False
    ) -> tuple[list[dict], list[dict], VaultStatus | None]:
        self.fetch_calls += 1
        return (
            list(self.items),
            list(self.folders),
            self.status() if include_status else None,
        )

    def sync(self, session: str) -> None:
        self.sync_calls += 1
        if self.fail_sync is not None:
            raise self.fail_sync
        if self.sync_calls == 1:
            self.items = [
                raw_item("a", "Alpha"),
                raw_item("b", "Beta", "2026-02-01T00:00:00Z"),
            ]


async def wait_for(pilot, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await pilot.pause(0.05)
    return predicate()


# ----------------------------------------------------------------- auto sync
async def test_auto_sync() -> None:
    from beautyward.app import BeautyWard
    from textual import events

    fake = FakeSyncClient()
    app = BeautyWard(demo=False, session="tok", sync_interval=0.25)
    app.client = fake
    async with app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(
            pilot,
            lambda: app._vault_ready and fake.sync_calls >= 1 and not app._syncing,
        ), "startup sync did not run"
        assert len(app.items) == 2, [i.name for i in app.items]
        assert app.query_one("#items").row_count == 2
        assert app._sync_state == "synced", app._sync_state
        assert app.last_sync
        assert "synced" in str(app.query_one("#header").render())

        # periodic background sync keeps running
        calls = fake.sync_calls
        assert await wait_for(pilot, lambda: fake.sync_calls > calls), "no periodic sync"

        # regaining terminal focus triggers a sync as well
        calls = fake.sync_calls
        app.post_message(events.AppFocus())
        assert await wait_for(
            pilot, lambda: fake.sync_calls > calls and not app._syncing
        ), "focus did not trigger sync"
        await pilot.pause(0.3)  # let any already-running periodic sync finish

        # an automatic network failure is non-fatal and shown in the header
        fake.fail_sync = BwNetworkError("network down")
        while app._syncing:
            await pilot.pause(0.05)
        calls = fake.sync_calls
        assert await wait_for(
            pilot,
            lambda: fake.sync_calls > calls and not app._syncing,
        )
        assert app._sync_state == "offline", app._sync_state
        assert len(app.items) == 2, "cached vault must remain usable offline"
        assert type(app.screen).__name__ == "Screen"

        # ... and the very next successful sync recovers automatically
        fake.fail_sync = None
        calls = fake.sync_calls
        assert await wait_for(
            pilot,
            lambda: fake.sync_calls > calls and not app._syncing,
        )
        assert app._sync_state == "synced", app._sync_state

    # a sync finishing while a modal is open is applied once the modal closes
    fake = FakeSyncClient()
    app = BeautyWard(demo=False, session="tok", sync_interval=0)
    app.client = fake
    async with app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(
            pilot, lambda: app._vault_ready and fake.sync_calls >= 1 and not app._syncing
        )
        app.open_item_by_id("a")
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "ItemScreen"
        fake.items = [
            raw_item("a", "Alpha"),
            raw_item("c", "Gamma", "2026-03-01T00:00:00Z"),
        ]
        app.request_sync("manual")
        assert await wait_for(pilot, lambda: not app._syncing)
        # modal still open: vault update is pending, not applied into the modal
        assert app._pending_sync is not None
        assert len(app.items) == 2  # old data still intact behind the modal
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert app._pending_sync is None
        assert sorted(i.name for i in app.items) == ["Alpha", "Gamma"]
        assert app.query_one("#items").row_count == 2


# ---------------------------------------------------------------------- mouse
async def test_mouse() -> None:
    from beautyward.app import BeautyWard
    from beautyward.screens import UnlockScreen
    from textual.coordinate import Coordinate

    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.5)
        sidebar = app.query_one("#sidebar")
        items = app.query_one("#items")

        # click a sidebar filter (Logins)
        await pilot.click("#sidebar", offset=(3, 4))
        await pilot.pause(0.25)
        assert app.filter.id == "type:login", app.filter.id
        assert items.row_count == 15
        # back to All items
        await pilot.click("#sidebar", offset=(3, 1))
        await pilot.pause(0.25)
        assert app.filter.id == "all", app.filter.id
        assert items.row_count == 26

        # click a column header to sort
        await pilot.click("#items", offset=(5, 0))
        await pilot.pause(0.2)
        assert app.sort_mode == "type", app.sort_mode
        await pilot.click("#items", offset=(20, 0))
        await pilot.pause(0.2)
        assert app.sort_mode == "name", app.sort_mode
        await pilot.click("#items", offset=(55, 0))
        await pilot.pause(0.2)
        assert app.sort_mode == "recent", app.sort_mode
        await pilot.click("#items", offset=(20, 0))
        await pilot.pause(0.2)
        assert app.sort_mode == "name", app.sort_mode

        # clickable sort chip in the quick stats
        await pilot.click("#quickstats", offset=(24, 1))
        await pilot.pause(0.2)
        assert app.sort_mode == "type", app.sort_mode
        await pilot.click("#quickstats", offset=(24, 1))
        await pilot.pause(0.2)
        await pilot.click("#quickstats", offset=(24, 1))
        await pilot.pause(0.2)
        assert app.sort_mode == "name", app.sort_mode

        # double-click a row to open the detail view
        reg = items._get_cell_region(Coordinate(0, 2))
        await pilot.click("#items", offset=(reg.x + 2, reg.y + 1), times=2)
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "ItemScreen", type(app.screen).__name__
        screen = app.screen

        # clickable key hints: reveal then close
        await pilot.click("#item-keys", offset=(18, 1))
        await pilot.pause(0.2)
        assert screen.reveal is True
        await pilot.click("#item-keys", offset=(2, 1))
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"

        # clicking the selected-item hint in the status bar opens the item
        bar_text = str(app.query_one("#statusbar").render())
        hint_x = bar_text.rfind("·") + 3
        await pilot.click("#statusbar", offset=(hint_x, 0))
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "ItemScreen", bar_text
        await pilot.click("#close")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"

        # Unlock screen: Unlock and Cancel buttons work with the mouse
        class FakeUnlock:
            def unlock(self, password: str) -> str:
                assert password == "secret"
                return "new-session"

        app.client = FakeUnlock()
        results: list[str | None] = []
        app.push_screen(UnlockScreen(email="x@y.z"), results.append)
        await pilot.pause(0.2)
        for ch in "secret":
            await pilot.press(ch)
        await pilot.click("#unlock-btn")
        await pilot.pause(0.3)
        assert results == ["new-session"], results
        assert type(app.screen).__name__ == "Screen"

        results.clear()
        app.push_screen(UnlockScreen(email="x@y.z"), results.append)
        await pilot.pause(0.2)
        await pilot.press("a", "b")
        await pilot.click("#unlock-cancel")
        await pilot.pause(0.2)
        assert results == [None], results


# ------------------------------------------------------ performance helpers
async def test_fast_search_and_navigation() -> None:
    from beautyward.app import BeautyWard

    demo = parse_items(
        __import__("beautyward.demo", fromlist=["demo_items"]).demo_items(),
        parse_folders(
            __import__("beautyward.demo", fromlist=["demo_folders"]).demo_folders()
        ),
    )
    assert all(item._search_blob is not None for item in demo)
    item = demo[0]
    first = item.search_blob()
    assert item.search_blob() is first
    item.folder = "ZZZ Folder"
    item.reindex()
    assert "zzz folder" in item.search_blob()

    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.5)
        visible_calls = 0
        original_visible = app._visible

        def counted_visible():
            nonlocal visible_calls
            visible_calls += 1
            return original_visible()

        app._visible = counted_visible  # type: ignore[method-assign]

        # moving the cursor must not re-filter / re-sort the whole vault
        await pilot.press("down", "down", "down")
        await pilot.pause(0.2)
        assert visible_calls == 0, visible_calls

        # fast typing is debounced into a single filtering pass
        await pilot.press("slash")
        await pilot.press("g", "i", "t")
        await pilot.pause(0.3)
        assert app.search_text == "git"
        assert app.query_one("#items").row_count == 3
        assert visible_calls == 1, visible_calls


def test_parallel_fetch() -> None:
    class SlowClient(BwClient):
        def __init__(self) -> None:
            super().__init__("/bin/true")

        def status(self) -> VaultStatus:
            time.sleep(0.15)
            return VaultStatus(state="unlocked", email="x@y.z")

        def list_items(self, session: str, *, trash: bool = False) -> list:
            time.sleep(0.15)
            return [raw_item("a", "A")]

        def list_folders(self, session: str) -> list:
            time.sleep(0.15)
            return []

    client = SlowClient()
    started = time.monotonic()
    items, folders, status = client.fetch_vault("s", include_status=True)
    elapsed = time.monotonic() - started
    assert status is not None and len(items) == 1 and folders == []
    assert elapsed < 0.40, f"fetch was not parallel ({elapsed:.2f}s)"


async def main() -> int:
    await test_auto_sync()
    print("auto sync OK")
    await test_mouse()
    print("mouse OK")
    await test_fast_search_and_navigation()
    print("fast search OK")
    test_parallel_fetch()
    print("parallel fetch OK")
    print("FEATURES OK")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except AssertionError as exc:
        print("FAILED:", exc)
        raise SystemExit(1)
