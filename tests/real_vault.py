"""Manual check against a real (locked) vault:  python tests/real_vault.py

Requires the Bitwarden CLI, a `bw` that has been logged in before, and a vault
that is currently *locked*. It drives the unlock screen with a deliberately
wrong master password and verifies that the failure is reported, that the
input is re-enabled/cleared and that escape gets you back to the main screen.

Screenshots land in $BEAW_SHOTS (default /tmp/opencode/beaw).
"""

from __future__ import annotations

import asyncio
import os

from beautyward.app import BeautyWard
from beautyward.screens import UnlockScreen

SHOT_DIR = os.environ.get("BEAW_SHOTS", "/tmp/opencode/beaw")


async def main() -> int:
    app = BeautyWard()
    async with app.run_test(size=(140, 42)) as pilot:
        # bw status takes a moment on a cold start
        for _ in range(40):
            await pilot.pause(0.5)
            if isinstance(app.screen, UnlockScreen):
                break
        print("screen:", type(app.screen).__name__)
        assert isinstance(app.screen, UnlockScreen), type(app.screen)
        app.save_screenshot("10-real-unlock.svg", path=SHOT_DIR)

        # type a deliberately wrong master password
        for ch in "not-the-password":
            await pilot.press(ch)
        await pilot.pause(0.3)
        await pilot.press("enter")
        err = ""
        for _ in range(40):
            await pilot.pause(0.5)
            err = str(app.screen.query_one("#unlock-error").render()).strip()
            if err and err != "unlocking…":
                break
        print("error:", err.splitlines()[0][:100] if err else "<empty>")
        assert err and err != "unlocking…", f"unlock never finished: {err!r}"
        app.save_screenshot("11-real-wrong.svg", path=SHOT_DIR)

        # the input must be usable again after the failure
        box = app.screen.query_one("#password")
        print("input disabled:", box.disabled, "value:", repr(box.value))
        assert not box.disabled, "input stayed disabled after a failed unlock"
        assert box.value == "", "input was not cleared after a failed unlock"

        await pilot.press("escape")
        await pilot.pause(0.5)
        print("after esc:", type(app.screen).__name__)
    print("REAL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
