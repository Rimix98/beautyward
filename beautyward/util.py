"""Misc helpers shared by the UI."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime

from rich.style import Style

__all__ = [
    "copy_text",
    "clear_text",
    "format_date",
    "format_clock",
    "truncate",
    "click_style",
]


def click_style(action: str, **style: object) -> Style:
    """Rich style that runs a Textual action when the text is clicked."""
    return Style(meta={"@click": action}, **style)


def _clipboard_helpers() -> list[list[str]]:
    helpers: list[list[str]] = []
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        helpers.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        if shutil.which("xclip"):
            helpers.append(["xclip", "-selection", "clipboard"])
        elif shutil.which("xsel"):
            helpers.append(["xsel", "--clipboard", "--input"])
    if shutil.which("pbcopy"):
        helpers.append(["pbcopy"])
    if shutil.which("clip.exe"):
        helpers.append(["clip.exe"])
    return helpers


def _write_helpers(text: str) -> None:
    payload = text.encode("utf-8")
    for argv in _clipboard_helpers():
        try:
            proc = subprocess.Popen(  # noqa: S603
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            assert proc.stdin is not None
            proc.stdin.write(payload)
            proc.stdin.close()
        except Exception:
            continue


def copy_text(app, text: str) -> None:
    """Put ``text`` on the clipboard.

    Uses Textual's OSC52 support (works over ssh) and additionally fires a
    detached system clipboard helper when one is available.
    """
    if not text:
        return
    try:
        app.copy_to_clipboard(text)
    except Exception:
        pass
    _write_helpers(text)


def clear_text(app) -> None:
    """Overwrite the clipboard with an empty value (auto-clear support)."""
    try:
        app.copy_to_clipboard("")
    except Exception:
        pass
    _write_helpers("")


def format_date(value: str) -> str:
    """Turn a bw ISO timestamp into ``2026-01-14 09:30``."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return dt.strftime("%Y-%m-%d %H:%M")


def format_clock(value: str) -> str:
    """Return the local ``HH:MM`` time of a bw ISO timestamp."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.strftime("%H:%M")


def truncate(value: str, width: int) -> str:
    if width <= 1 or len(value) <= width:
        return value
    return value[: width - 1] + "…"
