"""Unicode glyphs with an ASCII fallback for limited terminals."""

from __future__ import annotations

__all__ = ["G", "set_ascii", "is_ascii"]

_ascii = False


def set_ascii(value: bool) -> None:
    global _ascii
    _ascii = bool(value)


def is_ascii() -> bool:
    return _ascii


class _Glyphs:
    @property
    def star(self) -> str:
        return "*" if _ascii else "★"

    @property
    def lock(self) -> str:
        return "[lock]" if _ascii else "🔒"

    @property
    def bullet(self) -> str:
        return "-" if _ascii else "•"

    @property
    def bullets(self) -> str:
        return "----------" if _ascii else "•" * 12

    @property
    def up(self) -> str:
        return "^" if _ascii else "↑"

    @property
    def down(self) -> str:
        return "v" if _ascii else "↓"

    @property
    def sep(self) -> str:
        return "." if _ascii else "·"

    @property
    def chevron(self) -> str:
        return "v" if _ascii else "⌄"

    @property
    def external(self) -> str:
        return "->" if _ascii else "↗"

    @property
    def double_arrow(self) -> str:
        return ">" if _ascii else "»"

    @property
    def ellipsis(self) -> str:
        return "..." if _ascii else "…"

    @property
    def arrow_right(self) -> str:
        return "->" if _ascii else "→"

    @property
    def eye(self) -> str:
        return "eye" if _ascii else "👁"

    @property
    def archive(self) -> str:
        return "[a]" if _ascii else "↧"

    @property
    def spinner(self) -> tuple[str, ...]:
        if _ascii:
            return ("|", "/", "-", "\\")
        return ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


G = _Glyphs()
