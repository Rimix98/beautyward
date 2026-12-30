"""Colour palettes and theme helpers.

The CSS file uses ``$bw-*`` variables which are supplied by
:meth:`beautyward.app.BeautyWard.get_theme_variable_defaults`.  Rich renderables
cannot use CSS variables, so they call :func:`c` with the canonical Tokyo Night
hex value (or a semantic token) to translate it for the active palette.
"""

from __future__ import annotations

from typing import Any

__all__ = ["PALETTES", "TOKENS", "set_theme", "current_theme", "palette", "c"]

# canonical Tokyo Night colours -> semantic token
TOKENS = {
    "#16161e": "bg",
    "#1f2335": "panel",
    "#24283b": "panel-2",
    "#3b4261": "border",
    "#c0caf5": "fg",
    "#6c7292": "muted",
    "#7aa2f7": "accent",
    "#9ece6a": "green",
    "#e0af68": "yellow",
    "#f7768e": "red",
    "#bb9af7": "magenta",
    "#7dcfff": "cyan",
    "#293359": "selection",
    "#565f89": "dim",
    "#101014": "header-fg",
    "#334a7d": "highlight",
    "#4c5375": "disabled",
    "#7a819e": "dim",
}

PALETTES: dict[str, dict[str, str]] = {
    "tokyo-night": {
        "bg": "#16161e",
        "panel": "#1f2335",
        "panel-2": "#24283b",
        "border": "#3b4261",
        "fg": "#c0caf5",
        "muted": "#6c7292",
        "dim": "#565f89",
        "accent": "#7aa2f7",
        "green": "#9ece6a",
        "yellow": "#e0af68",
        "red": "#f7768e",
        "magenta": "#bb9af7",
        "cyan": "#7dcfff",
        "selection": "#293359",
        "highlight": "#334a7d",
        "disabled": "#4c5375",
        "header-fg": "#101014",
        "cursor-fg": "#ffffff",
    },
    "high-contrast": {
        "bg": "#000000",
        "panel": "#0a0a0a",
        "panel-2": "#161616",
        "border": "#8a8a8a",
        "fg": "#ffffff",
        "muted": "#d0d0d0",
        "dim": "#b0b0b0",
        "accent": "#00d7ff",
        "green": "#00ff87",
        "yellow": "#ffd700",
        "red": "#ff5f5f",
        "magenta": "#ff5fff",
        "cyan": "#00d7ff",
        "selection": "#005f87",
        "highlight": "#005f87",
        "disabled": "#8a8a8a",
        "header-fg": "#000000",
        "cursor-fg": "#ffffff",
    },
    "colorblind": {
        # Okabe-Ito inspired palette (safe for red/green colour blindness)
        "bg": "#0f1419",
        "panel": "#1a212b",
        "panel-2": "#222b38",
        "border": "#465266",
        "fg": "#e6edf3",
        "muted": "#98a6b8",
        "dim": "#7d8ea3",
        "accent": "#56b4e9",
        "green": "#009e73",
        "yellow": "#f0e442",
        "red": "#d55e00",
        "magenta": "#cc79a7",
        "cyan": "#56b4e9",
        "selection": "#264f78",
        "highlight": "#264f78",
        "disabled": "#6b7c91",
        "header-fg": "#0b1117",
        "cursor-fg": "#ffffff",
    },
}

_current = "tokyo-night"


def set_theme(name: str) -> None:
    """Select the active palette (unknown names fall back to Tokyo Night)."""
    global _current
    _current = name if name in PALETTES else "tokyo-night"


def current_theme() -> str:
    return _current


def palette(name: str | None = None) -> dict[str, str]:
    return PALETTES[name if name in PALETTES else _current]


def css_variables(name: str | None = None) -> dict[str, str]:
    """Values for the ``$bw-*`` variables in ``beautyward.css``."""
    colors = palette(name)
    out: dict[str, str] = {}
    for key, value in colors.items():
        out[f"bw-{key}"] = value
    return out


def c(value: Any) -> str:
    """Translate a canonical hex colour or token into the active palette."""
    if not isinstance(value, str) or not value.startswith("#"):
        token = str(value)
        return palette().get(token, value)
    lowered = value.lower()
    token = TOKENS.get(lowered)
    if token is None:
        return value
    return palette().get(token, value)
