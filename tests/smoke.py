"""Headless smoke test for beautyWard (run: python tests/smoke.py)."""

from __future__ import annotations

import asyncio
import os
import sys

SHOT_DIR = os.environ.get("BEAW_SHOTS", "/tmp/opencode/beaw")


async def main() -> int:
    from beautyward.app import BeautyWard

    os.makedirs(SHOT_DIR, exist_ok=True)
    app = BeautyWard(demo=True)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.6)
        name = app.save_screenshot("01-initial.svg", path=SHOT_DIR)
        print("screenshot:", name)

        items = app.query_one("#items")
        print("rows:", items.row_count, "selected:", app._selected_id)
        assert items.row_count > 0, "no rows rendered"

        # move around
        await pilot.press("down", "down", "down")
        await pilot.pause(0.2)
        print("after down:", app._selected_id)

        # search
        await pilot.press("slash")
        await pilot.pause(0.2)
        await pilot.press("g", "i", "t")
        await pilot.pause(0.4)
        print("query:", app.search_text, "rows:", items.row_count)
        app.save_screenshot("02-search.svg", path=SHOT_DIR)
        assert items.row_count < 10, "search did not filter"

        # clear
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert items.row_count > 20, "escape did not restore"

        # quick filters
        await pilot.press("3")
        await pilot.pause(0.3)
        print("filter after '3':", app.filter.id, "rows:", items.row_count)
        app.save_screenshot("03-logins.svg", path=SHOT_DIR)
        assert app.filter.kind == "type"

        await pilot.press("1")
        await pilot.pause(0.3)
        assert app.filter.id == "all"

        # sort cycle
        await pilot.press("o")
        await pilot.pause(0.2)
        assert app.sort_mode == "type", app.sort_mode

        # favorites via f
        await pilot.press("f")
        await pilot.pause(0.3)
        print("favorites:", items.row_count, app.filter.id)
        await pilot.press("f")
        await pilot.pause(0.2)

        # sidebar navigation
        await pilot.press("shift+tab")
        await pilot.pause(0.2)
        print("focused:", app.focused)
        await pilot.press("down", "down")
        await pilot.pause(0.3)
        print("sidebar filter:", app.filter.id)
        app.save_screenshot("04-sidebar.svg", path=SHOT_DIR)

        # open an item
        await pilot.press("tab")
        await pilot.pause(0.2)
        await pilot.press("enter")
        await pilot.pause(0.4)
        print("screen:", type(app.screen).__name__)
        app.save_screenshot("05-item.svg", path=SHOT_DIR)
        assert type(app.screen).__name__ == "ItemScreen"

        await pilot.press("r")
        await pilot.pause(0.3)
        app.save_screenshot("06-revealed.svg", path=SHOT_DIR)

        await pilot.press("escape")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen", type(app.screen).__name__

        # ---------------------------------------------------------- unlock modal
        from beautyward.screens import ErrorScreen, UnlockScreen
        from beautyward.vault import BwError

        class FakeClient:
            def unlock(self, password: str) -> str:
                raise BwError("Invalid master password. Please try again.")

        app.client = FakeClient()
        await app.push_screen(UnlockScreen(email="rimixmail@proton.me"))
        await pilot.pause(0.4)
        assert type(app.screen).__name__ == "UnlockScreen"
        app.save_screenshot("07-unlock.svg", path=SHOT_DIR)

        # the master password must never be rendered in plain text
        for ch in "wrong":
            await pilot.press(ch)
        await pilot.pause(0.3)
        box = app.screen.query_one("#password")
        rendered = str(box._value)
        print("masked:", repr(box.value), "->", repr(rendered))
        assert box.password is True, "input must be a password field"
        assert rendered == "•" * len(box.value), rendered
        assert "wrong" not in rendered and "wrong" not in str(box.render())
        assert "wrong" not in str(app.export_screenshot()), "plaintext leaked on screen"
        app.save_screenshot("07-unlock.svg", path=SHOT_DIR)

        await pilot.press("enter")
        await pilot.pause(0.8)
        assert box.value == "", f"field must be wiped on submit: {box.value!r}"
        error = app.screen.query_one("#unlock-error").render()
        print("unlock error:", str(error)[:60])
        assert "Invalid master password" in str(error), error
        assert "wrong" not in str(app.export_screenshot()), "plaintext leaked on screen"
        app.save_screenshot("08-unlock-error.svg", path=SHOT_DIR)

        await pilot.press("escape")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"
        app.client = None

        # ----------------------------------------------------------- error modal
        await app.push_screen(
            ErrorScreen(
                "bw not found",
                "the Bitwarden CLI is not installed or not on PATH.\n"
                "install it with your package manager, then press r to retry.",
            )
        )
        await pilot.pause(0.4)
        assert type(app.screen).__name__ == "ErrorScreen"
        app.save_screenshot("09-error.svg", path=SHOT_DIR)
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"

        # ------------------------------------------------- network failure path
        from beautyward.vault import BwNetworkError, VaultStatus

        class NetClient:
            def status(self):
                return VaultStatus(
                    state="unlocked",
                    email="you@example.com",
                    server_url="https://vault.bitwarden.com",
                )

            def list_items(self, session, trash=False):
                raise BwNetworkError(
                    "Unable to fetch ServerConfig from "
                    "https://vault.bitwarden.com/api FetchError: request to "
                    "https://vault.bitwarden.com/api/config failed, reason: "
                    "connect ETIMEDOUT 199.232.173.91:443"
                )

            def list_folders(self, session):
                raise BwNetworkError("network down")

        app.demo = False
        app.client = NetClient()
        app.session = "test-session"
        app._load_vault()
        for _ in range(30):  # includes one automatic network retry (1.5s)
            await pilot.pause(0.5)
            if type(app.screen).__name__ == "ErrorScreen":
                break
        assert type(app.screen).__name__ == "ErrorScreen", type(app.screen).__name__
        title = str(app.screen.query_one("#error-title").render())
        detail = str(app.screen.query_one("#error-detail").render())
        print("network title:", title)
        print("network detail:", detail.splitlines()[0][:70])
        assert "Cannot reach" in title, title
        assert "FetchError" in detail, detail
        assert type(app.screen).__name__ != "UnlockScreen"
        await pilot.pause(0.6)  # let the screen transition finish before shooting
        app.save_screenshot("12-no-network.svg", path=SHOT_DIR)

        # recovery: the demo button has to bring the vault back
        await pilot.press("d")
        await pilot.pause(1.0)
        assert type(app.screen).__name__ == "Screen", type(app.screen).__name__
        print("recovered rows:", items.row_count, "filter kept:", app.filter.id)
        assert items.row_count > 0, items.row_count

    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except AssertionError as exc:
        print("FAILED:", exc)
        raise SystemExit(1)
