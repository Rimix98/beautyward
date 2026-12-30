"""Small widgets used by the main screen."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from rich.cells import cell_len
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import OptionList, Static
from textual.widgets._option_list import Option

from .glyphs import G
from .models import Item, ItemType
from .themes import c
from .util import click_style, format_clock, format_date

__all__ = ["Filter", "VaultHeader", "StatusBar", "Sidebar", "PreviewPane", "render_preview"]


@dataclass(frozen=True, slots=True)
class Filter:
    """A row in the left hand sidebar."""

    id: str
    kind: str  # all | favorites | type | folder | trash
    label: str
    value: str = ""
    color: str = "#c0caf5"
    separator: bool = False

    @staticmethod
    def divider(label: str = "") -> "Filter":
        return Filter(id=f"--{label}", kind="separator", label=label, separator=True)


class VaultHeader(Static):
    """The single line banner at the very top."""

    can_focus = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._groups: list[list[tuple[str, str, bool]]] = []

    def set_info(
        self,
        *,
        email: str = "",
        server: str = "",
        items: int = 0,
        folders: int = 0,
        state: str = "",
        demo: bool = False,
        sync_state: str = "",
        last_sync: str = "",
        readonly: bool = False,
        backend: str = "",
    ) -> None:
        # (text, style, droppable) - droppable segments are removed first when
        # the terminal is too narrow to show everything on a single line.
        ink = c("#101014")
        groups: list[list[tuple[str, str | Style, bool]]] = []
        groups.append([("beautyWard  ", ink, False)])
        if demo:
            groups.append([("DEMO VAULT  ", ink, False)])
        elif email:
            groups.append([(f"{email}  ", ink, False)])
        if readonly:
            groups.append([("READ-ONLY  ", c("#5a1020"), True)])
        if backend == "serve" and not demo:
            groups.append([("SERVE  ", ink, True)])
        if state and not demo:
            color = c("#1a3b1a") if state == "unlocked" else c("#5a1020")
            groups.append([(f"{state.upper()}  ", color, True)])
        if sync_state and not demo:
            label, color = self._sync_label(sync_state, last_sync)
            # clicking the sync badge forces an immediate sync
            style = click_style(
                "app.sync", color=color, bold=True
            )
            groups.append([(f"{label}  ", style, True)])
        groups.append([(f"{items} items  ", ink, False)])
        if folders:
            groups.append([(f"{folders} folders  ", ink, True)])
        if server and not demo:
            groups.append([(server, c("#3b4261"), True)])
        self._groups = groups
        self._paint()

    @staticmethod
    def _sync_label(sync_state: str, last_sync: str) -> tuple[str, str]:
        if sync_state == "syncing":
            return "syncing…", c("#3d3210")
        if sync_state == "synced":
            clock = format_clock(last_sync)
            return (f"synced {clock}" if clock else "synced"), c("#12351f")
        if sync_state == "offline":
            return "offline", c("#5a1020")
        if sync_state == "locked":
            return "locked", c("#5a1020")
        if sync_state == "error":
            return "sync failed", c("#5a1020")
        return "", c("#101014")

    def _flatten(self, groups: list) -> Text:
        text = Text()
        for index, group in enumerate(groups):
            if index:
                text.append(f"{G.sep}  ", style=c("#3b4261"))
            for chunk, style, _droppable in group:
                text.append(chunk, style=style)
        return text

    def _paint(self) -> None:
        groups = list(self._groups)
        width = self.size.width or 10_000
        text = self._flatten(groups)
        while cell_len(text.plain) > width:
            drop = next(
                (i for i in range(len(groups) - 1, -1, -1) if groups[i][0][2]),
                None,
            )
            if drop is None:
                break
            groups.pop(drop)
            text = self._flatten(groups)
        if cell_len(text.plain) > width:
            cut = text.plain
            marker = G.ellipsis
            keep = max(0, width - cell_len(marker))
            while cut and cell_len(cut) > keep:
                cut = cut[:-1]
            text = text[: len(cut)]
            if width > 0:
                text.append(marker, style=c("#101014"))
        self.update(text)

    def on_resize(self, event) -> None:  # noqa: D102
        if getattr(self, "_groups", None):
            self.call_later(self._paint)


class StatusBar(Static):
    """Bottom line: what is filtered, what is selected, quick help."""

    can_focus = False

    def set_status(self, shown: int, total: int, filter_label: str, hint: str = "") -> None:
        text = Text()
        text.append(f"{G.double_arrow} ", style=f"bold {c('#101014')} on {c('#7aa2f7')}")
        text.append(f"{shown}/{total} ", style=f"bold {c('#c0caf5')}")
        text.append(
            f"shown  {G.sep}  filter: {filter_label} ", style=c("#6c7292")
        )
        if hint:
            # clicking the selected-item hint opens its detail view
            text.append(
                f"{G.sep}  {hint}",
                style=click_style("app.open_item", color=c("#9ece6a")),
            )
        self.update(text)


class Sidebar(OptionList):
    """Filter list: quick filters, type filters and vault folders."""

    can_focus = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.filters: list[Filter] = []
        self._counts: dict[str, int] = {}

    # ---------------------------------------------------------------- build
    def set_filters(self, filters: Iterable[Filter]) -> None:
        # Clear options while the old filter list is still active, then swap
        # both together, so queued OptionList messages can never look up an
        # option id in a mismatched filter list.
        self.clear_options()
        self.filters = list(filters)
        self._counts = {}
        for f in self.filters:
            if f.separator:
                self.add_option(
                    Option(
                        Text(f"  {f.label} ", style=f"bold {c('#4c5375')}"),
                        disabled=True,
                    )
                )
            else:
                self.add_option(Option(self._prompt(f), id=f.id))

    def _available(self) -> int:
        """Usable width for one option line."""
        width = self.size.width
        if width < 10:  # not laid out yet
            return 23
        return max(10, width - 1)

    def _prompt(self, f: Filter, count: int | None = None) -> Text:
        available = self._available()
        max_label = available - 5  # 4 chars for the count + 1 padding
        label = f.label
        if cell_len(label) > max_label:
            cut = label
            while cut and cell_len(cut) > max_label - 1:
                cut = cut[:-1]
            label = cut + "…"

        text = Text()
        text.append(label, style=f.color)
        pad = max(1, available - 4 - cell_len(label))
        text.append(" " * pad, style="")
        if count is None:
            text.append(" " * 4, style="")
        elif count < 0:
            text.append("   ?", style=f"bold {c('#565f89')}")
        else:
            text.append(
                f"{count:>4}",
                style=f"bold {c('#7aa2f7')}" if count else c("#7a819e"),
            )
        return text

    def update_counts(self, counts: dict[str, int]) -> None:
        self._counts = dict(counts)
        self._refresh_prompts()

    def _refresh_prompts(self) -> None:
        for f in self.filters:
            if f.separator:
                continue
            try:
                index = self.get_option_index(f.id)
            except Exception:
                continue
            count = self._counts.get(f.id, 0)
            self.replace_option_prompt_at_index(index, self._prompt(f, count))

    def on_resize(self, event) -> None:  # noqa: D102
        self.call_later(self._refresh_prompts)

    # ------------------------------------------------------------- current
    @property
    def current_filter(self) -> Filter | None:
        option = self.highlighted_option
        if option is None:
            return None
        for f in self.filters:
            if not f.separator and f.id == option.id:
                return f
        return None

    def select_filter(self, filter_id: str) -> None:
        try:
            index = self.get_option_index(filter_id)
        except Exception:
            return
        self.highlighted = index


# ------------------------------------------------------------------ preview
def render_preview(item: Item | None) -> Text:
    """Compact, secret-free preview of *item* for the side preview pane."""
    out = Text()
    if item is None:
        out.append("No item selected", style=f"italic {c('#6c7292')}")
        return out

    star = f"{G.star} " if item.favorite else ""
    out.append(f"{star}{item.name}\n", style=f"bold {c('#7aa2f7')}")
    out.append(f"{item.type.short}", style=f"bold {item.type.color}")
    if item.folder:
        out.append(f"  {G.chevron} ", style=c("#3b4261"))
        out.append(item.folder, style=c("#7dcfff"))
    if item.is_deleted:
        out.append("  deleted", style=c("#f7768e"))
    if item.is_archived:
        out.append(f"  {G.archive} archived", style=c("#bb9af7"))
    out.append("\n")
    if item.reprompt:
        out.append(f"  {G.lock} master password re-prompt\n", style=c("#e0af68"))
    out.append("\n")

    def field(label: str, value: str, color: str = "#c0caf5") -> None:
        out.append(f"{label:<10}", style=c("#6c7292"))
        out.append(f"{value}\n", style=c(color))

    if item.type is ItemType.LOGIN:
        if item.username:
            field("user", item.username, "#9ece6a")
        if item.password:
            field("password", G.bullets, "#6c7292")
        for uri in item.uris[:4]:
            field("url", uri, "#7aa2f7")
        field("2fa", "configured" if item.totp else "not set",
              "#9ece6a" if item.totp else "#e0af68")
    elif item.type is ItemType.CARD:
        field("card", item.card_summary, "#bb9af7")
        holder = str(item.card.get("cardholderName") or "").strip()
        if holder:
            field("holder", holder)
        exp = f"{item.card.get('expMonth') or '??'}/{item.card.get('expYear') or '????'}"
        field("expires", exp)
    elif item.type is ItemType.IDENTITY:
        summary = item.identity_summary
        if summary:
            field("identity", summary)
        company = str(item.identity.get("company") or "").strip()
        if company:
            field("company", company)

    if item.fields:
        names = ", ".join(f.name or "field" for f in item.fields[:4])
        field("fields", names, "#c0caf5")

    if item.notes:
        out.append("\n")
        out.append("notes\n", style=f"bold {c('#6c7292')}")
        note_lines = [line for line in item.notes.splitlines() if line.strip()]
        for line in note_lines[:7]:
            out.append(f"{line[:80]}\n", style=c("#c0caf5"))
        if len(note_lines) > 7:
            out.append(f"{G.ellipsis}\n", style=c("#565f89"))

    out.append("\n")
    modified = format_date(item.revision_date)[:10] or "—"
    out.append(f"modified {modified}", style=c("#565f89"))
    return out


class PreviewPane(VerticalScroll):
    """Right-hand side preview of the currently selected item."""

    can_focus = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._item: Item | None = None
        self._mounted = False

    def compose(self) -> ComposeResult:
        yield Static("", id="preview-content")

    def on_mount(self) -> None:
        self._mounted = True
        self._paint()

    def set_item(self, item: Item | None) -> None:
        self._item = item
        if self._mounted:
            self._paint()

    def _paint(self) -> None:
        try:
            self.query_one("#preview-content", Static).update(
                render_preview(self._item)
            )
        except Exception:
            pass
