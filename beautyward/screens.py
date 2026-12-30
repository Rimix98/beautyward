"""Modal screens: unlock, fatal error and the item detail view."""

from __future__ import annotations

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, OptionList, Select, Static, TextArea
from textual.widgets._option_list import Option

from .generator import generate_passphrase, generate_password, password_strength
from .glyphs import G
from .health import OLD_DAYS, HealthReport
from .models import Folder, Item, ItemType
from .themes import c
from .totp import parse_otpauth, seconds_left, totp
from .util import click_style, copy_text, format_date
from .vault import BwError, is_network_error

__all__ = [
    "UnlockScreen",
    "ErrorScreen",
    "ItemScreen",
    "HealthScreen",
    "PaletteScreen",
    "ItemEditScreen",
    "ConfirmScreen",
    "GeneratorScreen",
]



# --------------------------------------------------------------------- unlock
class UnlockScreen(ModalScreen[str | None]):
    """Ask for the Bitwarden master password, returns a session key."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, email: str = "", hint: str = "") -> None:
        super().__init__()
        self.email = email
        self.hint = hint
        self._busy = False
        self._password_box: Input | None = None
        self._toggle_button: Button | None = None
        self._buttons: tuple[Button, ...] = ()
        self._password_visible = False

    def compose(self) -> ComposeResult:
        title = f"{G.lock}  Unlock your vault"
        if self.email:
            title = f"{G.lock}  {self.email}"
        hint = self.hint or (
            f"Master password for {self.email}" if self.email else "Master password"
        )
        with Vertical(id="unlock-box"):
            yield Static(title, id="unlock-title")
            yield Static(hint, id="unlock-hint")
            with Horizontal(id="password-row"):
                yield Input(
                    placeholder="master password",
                    password=True,
                    id="password",
                    select_on_focus=False,
                )
                yield Button(
                    f"{G.eye} Show",
                    variant="default",
                    id="password-toggle",
                    tooltip="Show master password",
                )
            yield Static("", id="unlock-error")
            with Horizontal(id="unlock-buttons"):
                yield Button("Unlock", variant="primary", id="unlock-btn")
                yield Button("Cancel", variant="default", id="unlock-cancel")
            yield Static(
                f"enter unlock  {G.sep}  esc cancel  {G.sep}  bw unlocks the vault "
                "on this machine and hands over a session key",
                id="unlock-help",
            )

    def on_mount(self) -> None:
        self._password_box = self.query_one("#password", Input)
        self._toggle_button = self.query_one("#password-toggle", Button)
        self._buttons = (
            self.query_one("#unlock-btn", Button),
            self.query_one("#unlock-cancel", Button),
            self._toggle_button,
        )
        self._password_box.focus()

    def _box(self) -> Input:
        if self._password_box is None:
            self._password_box = self.query_one("#password", Input)
        return self._password_box

    def _toggle(self) -> Button:
        if self._toggle_button is None:
            self._toggle_button = self.query_one("#password-toggle", Button)
        return self._toggle_button

    def _all_buttons(self) -> tuple[Button, ...]:
        if not self._buttons:
            self._buttons = (
                self.query_one("#unlock-btn", Button),
                self.query_one("#unlock-cancel", Button),
                self._toggle(),
            )
        return self._buttons

    @on(Input.Submitted)
    def _submit(self, event: Input.Submitted) -> None:
        self._try_unlock(event.value)

    @on(Button.Pressed, "#unlock-btn")
    def _unlock_clicked(self) -> None:
        self._try_unlock(self.query_one("#password", Input).value)

    @on(Button.Pressed, "#unlock-cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()

    @on(Button.Pressed, "#password-toggle")
    def _toggle_password(self) -> None:
        box = self._box()
        if box.disabled:
            return
        selection = box.selection
        self._set_password_visible(bool(box.password))
        # keep the caret where it was: clicking the eye must not select all
        if self.focused is not box:
            box.focus()
        box.selection = selection

    def _set_password_visible(self, visible: bool) -> None:
        box = self._box()
        target_password = not visible
        if box.password != target_password:
            box.password = target_password
        button = self._toggle()
        label = f"{G.eye} Hide" if visible else f"{G.eye} Show"
        self._password_visible = bool(visible)
        if str(button.label) != label:
            button.label = label
            button.tooltip = (
                "Hide master password" if visible else "Show master password"
            )

    def _try_unlock(self, password: str) -> None:
        if not password or self._busy:
            return
        self._busy = True
        box = self._box()
        # wipe the field the moment we have the value: the only copy left is
        # the local variable handed to bw through --passwordenv
        box.value = ""
        box.disabled = True
        self._set_password_visible(False)
        for button in self._all_buttons():
            button.disabled = True
        self.query_one("#unlock-error", Static).update("unlocking…")
        self._unlock(password)

    @work(thread=True, exclusive=True)
    def _unlock(self, password: str) -> None:
        app = self.app
        client = getattr(app, "client", None)
        try:
            session = client.unlock(password)
        except BwError as exc:
            app.call_from_thread(self._failed, str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            app.call_from_thread(self._failed, repr(exc))
        else:
            app.call_from_thread(self._done, session)

    def _failed(self, message: str) -> None:
        self._busy = False
        box = self._box()
        box.disabled = False
        box.value = ""
        self._set_password_visible(False)
        box.focus()
        for button in self._all_buttons():
            button.disabled = False
        text = (message.splitlines() or ["unlock failed"])[0][:120] if message else "unlock failed"
        if is_network_error(text):
            text = "cannot reach the Bitwarden server - check your connection, then try again"
        self.query_one("#unlock-error", Static).update(Text(text, style=f"bold {c('#f7768e')}"))

    def _done(self, session: str) -> None:
        self._busy = False
        self.dismiss(session)

    def action_cancel(self) -> None:
        if self._busy:
            # An unlock request is in flight; letting the screen disappear now
            # would leave the worker sending its result to a dismissed screen.
            return
        self._box().value = ""  # never leave it behind
        self.dismiss(None)


# ---------------------------------------------------------------------- error
class ErrorScreen(ModalScreen[str]):
    """Fatal problem (bw missing, not logged in, ...) with escape hatches."""

    BINDINGS = [
        Binding("escape", "quit", "Quit", show=False),
        Binding("d", "demo", "Demo", show=False),
        Binding("r", "retry", "Retry", show=False),
    ]

    def __init__(self, title: str, detail: str, *, can_retry: bool = True) -> None:
        super().__init__()
        self.title_text = title
        self.detail = detail
        self.can_retry = can_retry

    def compose(self) -> ComposeResult:
        with Vertical(id="error-box"):
            yield Static(self.title_text, id="error-title")
            yield Static(self.detail, id="error-detail")
            with Horizontal(id="error-buttons"):
                if self.can_retry:
                    yield Button("Retry", variant="primary", id="retry")
                yield Button("Demo vault", variant="success", id="demo")
                yield Button("Quit", variant="error", id="quit")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id or "quit")

    def action_quit(self) -> None:
        self.dismiss("quit")

    def action_demo(self) -> None:
        self.dismiss("demo")

    def action_retry(self) -> None:
        if self.can_retry:
            self.dismiss("retry")


# ----------------------------------------------------------------------- item
class ItemScreen(ModalScreen[None]):
    """Full detail view for a single vault item."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("q", "close", "Close", show=False),
        Binding("r", "reveal", "Reveal"),
        Binding("c", "copy_username", "Copy user"),
        Binding("p", "copy_password", "Copy pass"),
        Binding("t", "copy_totp", "Copy 2FA"),
        Binding("u", "open_url", "Open URL"),
        Binding("f", "toggle_favorite", "Favorite", show=False),
    ]

    def __init__(self, item: Item) -> None:
        super().__init__()
        self.item = item
        self.reveal = False
        self._timer = None
        # Both the masked and the revealed body are rendered once and reused
        # when the user toggles reveal, keeping the switch instant.
        self._body_cache: dict[bool, Text] = {}
        self._warned = False

    # ----------------------------------------------------------------- build
    def compose(self) -> ComposeResult:
        # Pre-render both the masked and the revealed body so toggling secrets
        # is an instant swap with no re-rendering on the key press.
        current = self.reveal
        try:
            self.reveal = False
            self._body_cache[False] = self._body()
            self.reveal = True
            self._body_cache[True] = self._body()
        finally:
            self.reveal = current
        initial_body = self._body_cache[self.reveal]
        with Vertical(id="item-box"):
            yield Static(self._title(), id="item-title")
            # scroll container so long notes/details work with mouse wheel too
            with VerticalScroll(id="item-body"):
                yield Static(initial_body, id="item-body-content")
            yield Static(self._keys(), id="item-keys")
            yield Button("Close", variant="default", id="close")

    def _content_widget(self) -> Static:
        return self.query_one("#item-body-content", Static)

    def on_mount(self) -> None:
        body = self.query_one("#item-body", VerticalScroll)
        body.can_focus = True
        body.focus()
        if self.item.totp:
            self._timer = self.set_interval(1.0, self._tick)

    def _tick(self) -> None:
        self._body_cache.clear()
        self._content_widget().update(self._body())

    def _cached_body(self) -> Text:
        body = self._body_cache.get(self.reveal)
        if body is None:
            body = self._body()
            self._body_cache[self.reveal] = body
        return body

    def on_unmount(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    # ---------------------------------------------------------------- render
    def _title(self) -> Text:
        text = Text()
        star = f"{G.star} " if self.item.favorite else ""
        text.append(f"{star}{self.item.name}", style=f"bold {c('#7aa2f7')}")
        text.append("   ", style="")
        text.append(self.item.type.short, style=f"bold {self.item.type.color}")
        if self.item.folder:
            text.append(f"   {G.chevron} ", style=f"{c('#3b4261')}")
            text.append(self.item.folder, style=f"{c('#7dcfff')}")
        if self.item.is_archived:
            text.append(f"   {G.archive} archived", style=f"bold {c('#bb9af7')}")
        return text

    def _keys(self) -> Text:
        keys = [
            ("esc", "close", "screen.close"),
            ("r", "reveal", "screen.reveal"),
            ("c", "copy user", "screen.copy_username"),
            ("p", "copy pass", "screen.copy_password"),
        ]
        if self.item.totp:
            keys.append(("t", "copy 2FA", "screen.copy_totp"))
        if self.item.uris:
            keys.append(("u", "open url", "screen.open_url"))
        if self._can_favorite():
            label = "unfavorite" if self.item.favorite else "favorite"
            keys.append(("f", label, "screen.toggle_favorite"))
        text = Text()
        for index, (key, desc, action) in enumerate(keys):
            if index:
                text.append("   ", style="")
            # every key hint doubles as a clickable mouse button
            text.append(f" {key} ", style=click_style(action, bold=True, color=c("#101014"), bgcolor=c("#7aa2f7")))
            text.append(f" {desc}", style=click_style(action, color=c("#6c7292")))
        return text

    def _can_favorite(self) -> bool:
        app = self.app
        return bool(
            getattr(app, "_vault_ready", False)
            and not getattr(app, "readonly", False)
            and not self.item.is_deleted
            and not self.item.is_archived
        )

    def action_toggle_favorite(self) -> None:
        """Toggle the favorite flag on the item currently shown."""
        app = self.app
        toggle = getattr(app, "toggle_favorite", None)
        if not callable(toggle) or not self._can_favorite():
            return
        toggle(self.item)
        self._body_cache.clear()
        self._content_widget().update(self._cached_body())
        self.query_one("#item-title", Static).update(self._title())
        self.query_one("#item-keys", Static).update(self._keys())

    def _line(self, label: str, value, style: str = "#c0caf5") -> Text:
        line = Text()
        line.append(f"{label:<10}", style=f"{c('#6c7292')}")
        if isinstance(value, Text):
            line.append_text(value)
        else:
            line.append(str(value), style=c(style))
        return line

    def _join(self, lines: list[Text]) -> Text:
        out = Text()
        for index, line in enumerate(lines):
            if index:
                out.append("\n")
            out.append_text(line)
        return out

    def _body(self) -> Text:
        item = self.item
        lines: list[Text] = []

        lines.append(self._line("type", Text(item.type.label, style=f"bold {item.type.color}")))
        if item.folder:
            lines.append(self._line("folder", item.folder, "#7dcfff"))
        if item.is_archived:
            lines.append(self._line("status", "archived", "#bb9af7"))

        if item.type is ItemType.LOGIN:
            if item.username:
                lines.append(self._line("user", item.username, "#9ece6a"))
            lines.append(
                self._line(
                    "password",
                    Text(G.bullets if not self.reveal else item.password,
                         style=c("#e0af68") if self.reveal else c("#6c7292")),
                )
            )
            if item.password_history:
                if not self.reveal:
                    lines.append(
                        self._line(
                            "history",
                            f"{len(item.password_history)} archived password"
                            f"{'s' if len(item.password_history) != 1 else ''} "
                            f"{G.sep} press r to reveal",
                            "#6c7292",
                        )
                    )
                else:
                    for index, entry in enumerate(item.password_history[:10]):
                        label = "history" if index == 0 else ""
                        value = Text(
                            entry.get("password") or "",
                            style=c("#e0af68"),
                        )
                        used = format_date(entry.get("lastUsedDate") or "")[:10]
                        if used:
                            value.append(f"  {G.sep}  last used {used}", style=c("#6c7292"))
                        lines.append(self._line(label, value))
            if item.uris:
                uris = Text()
                for index, uri in enumerate(item.uris):
                    if index:
                        uris.append("\n" + " " * 10, style="")
                    # clicking a URL opens it in the browser
                    uris.append(
                        uri,
                        style=click_style(
                            f"screen.open_url({index})",
                            color=c("#7aa2f7"),
                            underline=True,
                        ),
                    )
                lines.append(self._line("url", uris))
            if item.totp:
                code = totp(item.totp)
                params = parse_otpauth(item.totp)
                left = seconds_left(params["period"] if params else 30)
                if code:
                    value = Text()
                    value.append(code, style=f"bold {c('#9ece6a')}")
                    value.append(f"   refresh in {left:02d}s", style=f"{c('#6c7292')}")
                else:
                    value = Text("invalid otpauth uri", style=f"{c('#f7768e')}")
                lines.append(self._line("2fa", value))

        elif item.type is ItemType.CARD:
            number = str(item.card.get("number") or "")
            masked = ("•" * max(0, len(number) - 4) + number[-4:]) if number else ""
            lines.append(self._line("holder", item.card.get("cardholderName") or "—"))
            lines.append(self._line("brand", item.card.get("brand") or "—", "#bb9af7"))
            lines.append(
                self._line(
                    "number",
                    Text(masked if not self.reveal else number,
                         style=c("#e0af68") if self.reveal else c("#6c7292")),
                )
            )
            expiry = f"{item.card.get('expMonth') or '??'}/{item.card.get('expYear') or '????'}"
            lines.append(self._line("expires", expiry))
            lines.append(
                self._line(
                    "cvv",
                    Text(str(item.card.get("code") or "") if self.reveal else G.bullets[:4],
                         style=c("#e0af68") if self.reveal else c("#6c7292")),
                )
            )

        elif item.type is ItemType.IDENTITY:
            mapping = [
                ("name", ("firstName", "middleName", "lastName")),
                ("company", ("company",)),
                ("email", ("email",)),
                ("phone", ("phone",)),
                ("username", ("username",)),
                ("address", ("address1", "address2", "city", "postalCode", "country")),
                ("ssn", ("ssn",)),
                ("passport", ("passportNumber",)),
                ("licence", ("licenseNumber",)),
            ]
            for label, keys in mapping:
                value = " ".join(
                    str(item.identity.get(k) or "").strip() for k in keys
                ).strip()
                if value:
                    lines.append(self._line(label, value))

        # custom fields -------------------------------------------------
        for field in item.fields:
            hidden = field.kind == "hidden" and not self.reveal
            shown = G.bullets if hidden else field.value
            style = c("#6c7292") if hidden else c("#c0caf5")
            label = field.name or ("secret" if hidden else "field")
            lines.append(self._line(label[:10], shown, style))

        # notes ---------------------------------------------------------
        if item.notes:
            lines.append(Text(""))
            lines.append(Text("notes", style=f"bold {c('#6c7292')}"))
            for raw in item.notes.splitlines() or [""]:
                lines.append(Text(raw, style=f"{c('#c0caf5')}"))

        # meta ----------------------------------------------------------
        lines.append(Text(""))
        meta = Text()
        meta.append("modified ", style=f"{c('#565f89')}")
        meta.append(format_date(item.revision_date) or "—", style=f"{c('#6c7292')}")
        meta.append("   created ", style=f"{c('#565f89')}")
        meta.append(format_date(item.creation_date) or "—", style=f"{c('#6c7292')}")
        if item.reprompt:
            meta.append(f"   {G.lock} master password re-prompt", style=c("#e0af68"))
        lines.append(meta)

        return self._join(lines)

    # --------------------------------------------------------------- actions
    def action_close(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self.dismiss(None)

    @on(Button.Pressed, "#close")
    def _close_button(self) -> None:
        self.action_close()

    def action_reveal(self) -> None:
        self.reveal = not self.reveal
        self._content_widget().update(self._cached_body())
        if self.reveal and not self._warned:
            self._warned = True
            self.app.notify("sensitive values revealed", severity="warning")

    def _copy(self, value: str, what: str) -> None:
        app = self.app
        helper = getattr(app, "copy_with_clear", None)
        if callable(helper):
            helper(value, what)
            return
        if not value:
            app.notify(f"nothing to copy for {what}", severity="warning")
            return
        copy_text(app, value)
        app.notify(f"{what} copied to clipboard")

    def action_copy_username(self) -> None:
        self._copy(self.item.username, "username")

    def action_copy_password(self) -> None:
        self._copy(self.item.password, "password")

    def action_copy_totp(self) -> None:
        self._copy(totp(self.item.totp) or "", "2fa code")

    def action_open_url(self, index: int = 0) -> None:
        if not self.item.uris:
            uri = ""
        else:
            index = max(0, min(int(index), len(self.item.uris) - 1))
            uri = self.item.uris[index]
        if not uri:
            self.app.notify("item has no url", severity="warning")
            return
        if uri.startswith("androidapp://") or uri.startswith("iosapp://"):
            self.app.notify(uri, title="mobile app link")
            return
        import webbrowser

        try:
            webbrowser.open(uri)
            self.app.notify(f"opened {uri}")
        except Exception as exc:  # pragma: no cover - depends on desktop
            self.app.notify(f"could not open browser: {exc}", severity="error")


# --------------------------------------------------------------------- health
def _join_lines(lines: list[Text]) -> Text:
    out = Text()
    for index, line in enumerate(lines):
        if index:
            out.append("\n")
        out.append_text(line)
    return out


class HealthScreen(ModalScreen[str | None]):
    """Local vault health report (works without a Bitwarden premium plan).

    Returns an optional filter id (e.g. ``"health:reused"``) when the user asks
    to show one of the checks in the main table.
    """

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("q", "close", "Close", show=False),
        Binding("f", "filter_reused", "Reused in table", show=False),
        Binding("w", "filter_weak", "Weak in table", show=False),
        Binding("o", "filter_old", "Old in table", show=False),
        Binding("t", "filter_no2fa", "Missing 2FA", show=False),
        Binding("i", "filter_http", "Insecure URLs", show=False),
    ]

    def __init__(self, report: HealthReport) -> None:
        super().__init__()
        self.report = report
        self._by_id = {item.id: item for item in report.items}
        self._order: list[str] = []
        self._index: dict[str, int] = {}

    # ----------------------------------------------------------------- build
    def compose(self) -> ComposeResult:
        with Vertical(id="health-box"):
            yield Static(self._title(), id="health-title")
            yield Static(self._summary(), id="health-summary")
            with VerticalScroll(id="health-body"):
                yield Static(self._body(), id="health-body-content")
            yield Static(self._keys(), id="health-keys")

    def _fit_body(self) -> None:
        """Keep the scrolling report inside small terminals."""
        height = self.app.size.height or 40
        max_height = min(22, max(4, int(height * 0.9) - 10))
        self.query_one("#health-body", VerticalScroll).styles.max_height = max_height

    def on_mount(self) -> None:
        self._fit_body()
        self.query_one("#health-body", VerticalScroll).focus()

    def on_resize(self, event) -> None:  # noqa: D102
        self._fit_body()

    def _register(self, item: Item) -> int:
        index = self._index.get(item.id)
        if index is None:
            index = len(self._order)
            self._order.append(item.id)
            self._index[item.id] = index
        return index

    def _title(self) -> Text:
        report = self.report
        text = Text()
        text.append("Vault health", style=f"bold {c('#7aa2f7')}")
        text.append("   ", style="")
        text.append(f"{report.score}/100", style=f"bold {report.score_color}")
        text.append(f"  {report.score_label}", style=report.score_color)
        text.append(f"   {report.login_count} logins checked", style=f"{c('#6c7292')}")
        return text

    def _summary(self) -> Text:
        report = self.report
        groups = len(report.reused_groups)
        parts = [
            f"{groups} reused group{'s' if groups != 1 else ''} "
            f"({report.reused_count} items)",
            f"{len(report.weak)} weak",
            f"{len(report.old)} old",
            f"{len(report.missing_2fa)} no 2FA",
        ]
        if report.insecure:
            parts.append(f"{len(report.insecure)} insecure URL")
        text = Text()
        text.append(f"  {G.sep}  ".join(parts), style=f"{c('#6c7292')}")
        text.append("\n")
        text.append(
            "Computed locally from your unlocked vault — no Bitwarden premium needed.",
            style=f"{c('#565f89')}",
        )
        return text

    def _item_line(self, item: Item, suffix: str = "") -> Text:
        index = self._register(item)
        action = f"screen.open_index({index})"

        def style(**kwargs) -> object:
            return click_style(action, **kwargs)

        line = Text()
        line.append(f"    {G.bullet} ", style=c("#3b4261"))
        line.append(
            item.name,
            style=style(
                bold=True, color=c("#f7768e") if item.is_deleted else c("#c0caf5")
            ),
        )
        detail = item.detail
        if detail and detail != item.name:
            line.append(f"  {detail}", style=style(color=c("#6c7292")))
        if item.folder:
            line.append(f"  {G.chevron} {item.folder}", style=style(color=c("#7dcfff")))
        if suffix:
            line.append(f"  — {suffix}", style=style(color=c("#e0af68")))
        return line

    def _section(
        self, title: str, summary: str, color: str, action: str
    ) -> Text:
        line = Text()
        line.append(title, style=f"bold {color}")
        line.append(f"   {summary}", style=f"{c('#6c7292')}")
        line.append(
            f"   show in table {G.external}",
            style=click_style(action, color=c("#7aa2f7"), underline=True),
        )
        return line

    def _body(self) -> Text:
        report = self.report
        lines: list[Text] = []

        def none(message: str) -> Text:
            return Text(f"    {message}", style=f"{c('#565f89')}")

        groups = len(report.reused_groups)
        reused_summary = (
            f"{groups} group{'s' if groups != 1 else ''} {G.sep} "
            f"{report.reused_count} items"
        )
        lines.append(
            self._section(
                "Repeated passwords",
                reused_summary,
                c("#f7768e"),
                "screen.filter_reused",
            )
        )
        if report.reused_groups:
            for group in report.reused_groups:
                heading = Text()
                heading.append(
                    f"  {group.count} items share the same password",
                    style=f"bold {c('#e0af68')}",
                )
                heading.append(
                    f"  {G.sep}  {group.password_length} chars", style=f"{c('#6c7292')}"
                )
                lines.append(heading)
                for item in group.items:
                    lines.append(self._item_line(item))
                lines.append(Text(""))
        else:
            lines.append(none("no reused passwords — nice!"))

        lines.append(
            self._section(
                "Weak passwords",
                str(len(report.weak)),
                c("#e0af68"),
                "screen.filter_weak",
            )
        )
        if report.weak:
            for entry in report.weak:
                lines.append(self._item_line(entry.item, entry.reason))
        else:
            lines.append(none("no weak passwords"))

        lines.append(
            self._section(
                f"Old passwords (over {OLD_DAYS} days)",
                str(len(report.old)),
                c("#e0af68"),
                "screen.filter_old",
            )
        )
        if report.old:
            for item in report.old:
                modified = format_date(item.revision_date)[:10] or "unknown"
                lines.append(self._item_line(item, f"modified {modified}"))
        else:
            lines.append(none("no old passwords"))

        lines.append(
            self._section(
                "Missing 2FA",
                str(len(report.missing_2fa)),
                c("#bb9af7"),
                "screen.filter_no2fa",
            )
        )
        if report.missing_2fa:
            for item in report.missing_2fa:
                lines.append(self._item_line(item))
        else:
            lines.append(none("all logins have a 2FA secret stored"))

        if report.insecure:
            lines.append(
                self._section(
                    "Unsecured URLs (http://)",
                    str(len(report.insecure)),
                    c("#7dcfff"),
                    "screen.filter_http",
                )
            )
            for entry in report.insecure:
                lines.append(self._item_line(entry.item, entry.uri))

        return _join_lines(lines)

    def _keys(self) -> Text:
        keys = [
            ("esc", "close", "screen.close"),
            ("f", "reused in table", "screen.filter_reused"),
            ("w", "weak in table", "screen.filter_weak"),
            ("t", "missing 2FA", "screen.filter_no2fa"),
        ]
        text = Text()
        for index, (key, desc, action) in enumerate(keys):
            if index:
                text.append("   ", style="")
            text.append(
                f" {key} ",
                style=click_style(
                    action, bold=True, color=c("#101014"), bgcolor=c("#7aa2f7")
                ),
            )
            text.append(f" {desc}", style=click_style(action, color=c("#6c7292")))
        return text

    # --------------------------------------------------------------- actions
    def action_open_index(self, index: int = 0) -> None:
        try:
            position = int(index)
        except (TypeError, ValueError):
            return
        if not 0 <= position < len(self._order):
            return
        item = self._by_id.get(self._order[position])
        if item is None:
            return
        self.app.push_screen(ItemScreen(item))

    def action_close(self) -> None:
        self.dismiss(None)

    def action_filter_reused(self) -> None:
        self.dismiss("health:reused")

    def action_filter_weak(self) -> None:
        self.dismiss("health:weak")

    def action_filter_old(self) -> None:
        self.dismiss("health:old")

    def action_filter_no2fa(self) -> None:
        self.dismiss("health:no2fa")

    def action_filter_http(self) -> None:
        self.dismiss("health:http")


# ------------------------------------------------------------------- palette
class PaletteScreen(ModalScreen[str | None]):
    """Quick-launch palette (Ctrl+P): fuzzy-find an item and open it."""

    BINDINGS = [
        Binding("escape", "cancel", "Close", show=False),
        Binding("down", "next_match", "Next", show=False),
        Binding("up", "prev_match", "Previous", show=False),
    ]

    def __init__(self, items: list[Item], health_ids: dict[str, set[str]] | None = None) -> None:
        super().__init__()
        self.items = list(items)
        self.health_ids = health_ids or {}
        self._matches: list[Item] = []
        self._index = None
        self._index_ready = False

    def compose(self) -> ComposeResult:
        with Vertical(id="palette-box"):
            yield Static("Quick open", id="palette-title")
            yield Input(
                placeholder="type to search — type:login, has:totp, is:weak, ~fuzzy, -exclude",
                id="palette-input",
            )
            yield OptionList(id="palette-list")
            yield Static(
                f"{G.up}{G.down} move  {G.sep}  enter open  {G.sep}  esc close",
                id="palette-keys",
            )

    def on_mount(self) -> None:
        self.query_one("#palette-input", Input).focus()

    def _refresh_matches(self, text: str) -> None:
        from .search import build_index, rank_items, rank_with_index

        if (text or "").strip():
            if not self._index_ready:
                self._index = build_index(self.items, self.health_ids)
                self._index_ready = True
            if self._index is not None:
                matches = rank_with_index(self._index, self.items, text)
            else:
                matches = rank_items(self.items, text, self.health_ids)
            self._matches = matches[:60]
        else:
            self._matches = []
        options = self.query_one("#palette-list", OptionList)
        options.clear_options()
        for item in self._matches:
            prompt = Text()
            if item.favorite:
                prompt.append(f"{G.star} ", style=c("#e0af68"))
            prompt.append(item.name, style=f"bold {c('#c0caf5')}")
            detail = item.detail
            if detail and detail != item.name:
                prompt.append(f"  {detail}", style=c("#6c7292"))
            prompt.append(f"  {item.type.short}", style=item.type.color)
            if item.folder:
                prompt.append(f"  {G.chevron} {item.folder}", style=c("#7dcfff"))
            options.add_option(Option(prompt, id=item.id))
        if self._matches:
            options.highlighted = 0
        self.query_one("#palette-keys", Static).update(
            f"{len(self._matches)} match{'es' if len(self._matches) != 1 else ''}"
            f"  {G.sep}  {G.up}{G.down} move  {G.sep}  enter open  {G.sep}  esc close"
        )

    @on(Input.Changed, "#palette-input")
    def _changed(self, event: Input.Changed) -> None:
        self._refresh_matches(event.value)

    @on(Input.Submitted, "#palette-input")
    def _submitted(self, event: Input.Submitted) -> None:
        options = self.query_one("#palette-list", OptionList)
        option = options.highlighted_option
        if option is not None and option.id:
            self.dismiss(str(option.id))
            return
        if self._matches:
            self.dismiss(self._matches[0].id)

    @on(OptionList.OptionSelected, "#palette-list")
    def _selected(self, event: OptionList.OptionSelected) -> None:
        if event.option is not None and event.option.id:
            self.dismiss(str(event.option.id))

    def _move(self, delta: int) -> None:
        options = self.query_one("#palette-list", OptionList)
        if not options.option_count:
            return
        current = options.highlighted or 0
        options.highlighted = max(0, min(options.option_count - 1, current + delta))

    def action_next_match(self) -> None:
        self._move(1)

    def action_prev_match(self) -> None:
        self._move(-1)

    def action_cancel(self) -> None:
        self.dismiss(None)


# ---------------------------------------------------------------------- edit
class ItemEditScreen(ModalScreen[dict | None]):
    """Create or edit an item.  Returns a field dict or ``None`` on cancel."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+s", "save", "Save", show=False),
    ]

    def __init__(
        self,
        item: Item | None,
        folders: list[Folder],
        *,
        readonly: bool = False,
    ) -> None:
        super().__init__()
        self.item = item
        self.folders = list(folders)
        self.readonly = readonly
        self._type_labels = [
            (label, value)
            for label, value in (
                ("Login", "login"),
                ("Secure note", "note"),
                ("Card", "card"),
                ("Identity", "identity"),
            )
        ]
        self._initial_type = self._type_for_item(item)
        self._initial_folder = item.folder_id if item and item.folder_id else Select.NULL
        self._login_fields = ("edit-username", "edit-password", "edit-url", "edit-totp")

    @staticmethod
    def _type_for_item(item: Item | None) -> str:
        if item is None:
            return "login"
        return {
            ItemType.LOGIN: "login",
            ItemType.NOTE: "note",
            ItemType.CARD: "card",
            ItemType.IDENTITY: "identity",
        }.get(item.type, "login")

    def compose(self) -> ComposeResult:
        item = self.item
        title = f"Edit {item.name}" if item else "Add item"
        keys = [
            ("enter", "next / save", "screen.focus_or_save"),
            ("ctrl+s", "save", "screen.save"),
            ("esc", "cancel", "screen.cancel"),
        ]
        key_hint = Text()
        for index, (key, desc, action) in enumerate(keys):
            if index:
                key_hint.append("   ", style="")
            key_hint.append(
                f" {key} ",
                style=click_style(
                    action, bold=True, color=c("#101014"), bgcolor=c("#7aa2f7")
                ),
            )
            key_hint.append(f" {desc}", style=click_style(action, color=c("#6c7292")))
        with Vertical(id="edit-box"):
            yield Static(title, id="edit-title")
            with VerticalScroll(id="edit-body"):
                yield Input(
                    value=item.name if item else "",
                    placeholder="name (required)",
                    id="edit-name",
                    tooltip="Name (required)",
                )
                yield Select(
                    self._type_labels,
                    value=self._initial_type,
                    allow_blank=False,
                    id="edit-type",
                    tooltip="Item type",
                )
                yield Select(
                    [(folder.name, folder.id) for folder in self.folders],
                    value=self._initial_folder,
                    prompt="No folder",
                    allow_blank=True,
                    id="edit-folder",
                    tooltip="Folder",
                )
                yield Input(
                    value=item.username if item else "",
                    placeholder="username / email",
                    id="edit-username",
                    tooltip="Username / email",
                )
                yield Input(
                    value=item.password if item else "",
                    placeholder="password",
                    password=True,
                    id="edit-password",
                    tooltip="Password (hidden)",
                )
                yield Input(
                    value=(item.uris[0] if item and item.uris else ""),
                    placeholder="https://example.com",
                    id="edit-url",
                    tooltip="Primary URL",
                )
                yield Input(
                    value=item.totp if item else "",
                    placeholder="otpauth://totp/... (2FA secret)",
                    id="edit-totp",
                    tooltip="2FA secret (otpauth:// URI)",
                )
                yield TextArea(
                    text=item.notes if item else "",
                    id="edit-notes",
                    show_line_numbers=False,
                )
                with Horizontal(id="edit-field-row"):
                    yield Checkbox(
                        "Favorite",
                        value=bool(item.favorite) if item else False,
                        id="edit-favorite",
                    )
                    yield Checkbox(
                        "Re-prompt",
                        value=bool(item.reprompt) if item else False,
                        id="edit-reprompt",
                    )
                yield Static("", id="edit-error")
            with Horizontal(id="edit-buttons"):
                yield Button("Save", variant="primary", id="edit-save")
                yield Button("Generate", variant="default", id="edit-generate")
                yield Button("Cancel", variant="default", id="edit-cancel")
            yield Static(key_hint, id="edit-keys")

    def on_mount(self) -> None:
        self.query_one("#edit-name", Input).focus()
        self._update_type_fields()

    def _update_type_fields(self) -> None:
        """Show login-only inputs only when the Login type is selected."""
        try:
            type_value = self.query_one("#edit-type", Select).value
        except Exception:
            return
        is_login = type_value == "login"
        for widget_id in self._login_fields:
            try:
                self.query_one(f"#{widget_id}").display = is_login
            except Exception:
                continue

    @on(Select.Changed, "#edit-type")
    def _type_changed(self, event: Select.Changed) -> None:
        self._update_type_fields()

    def _error(self, message: str) -> None:
        self.query_one("#edit-error", Static).update(
            Text(message, style=f"bold {c('#f7768e')}")
        )

    @on(Button.Pressed, "#edit-cancel")
    def _cancel_clicked(self) -> None:
        self.action_cancel()

    @on(Button.Pressed, "#edit-save")
    def _save_clicked(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#edit-generate")
    def _generate_clicked(self) -> None:
        value = generate_password(20)
        self.query_one("#edit-password", Input).value = value
        self.query_one("#edit-password", Input).focus()
        self.app.notify("new password generated in the password field")

    @on(Input.Submitted, "#edit-name")
    @on(Input.Submitted, "#edit-username")
    @on(Input.Submitted, "#edit-password")
    @on(Input.Submitted, "#edit-url")
    @on(Input.Submitted, "#edit-totp")
    def _input_submitted(self, event: Input.Submitted) -> None:
        self.action_save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_focus_type(self) -> None:
        self.query_one("#edit-type", Select).focus()

    def action_focus_folder(self) -> None:
        self.query_one("#edit-folder", Select).focus()

    def action_focus_or_save(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        name = self.query_one("#edit-name", Input).value.strip()
        if not name:
            self._error("name is required")
            self.query_one("#edit-name", Input).focus()
            return
        if self.readonly:
            self._error("read-only mode")
            return
        type_value = self.query_one("#edit-type", Select).value
        if not isinstance(type_value, str) or type_value == Select.NULL:
            type_value = "login"
        folder_value = self.query_one("#edit-folder", Select).value
        folder_id = folder_value if isinstance(folder_value, str) and folder_value != Select.NULL else None
        url = self.query_one("#edit-url", Input).value.strip()
        payload = {
            "name": name,
            "type": type_value,
            "username": self.query_one("#edit-username", Input).value,
            "password": self.query_one("#edit-password", Input).value,
            "url": url,
            "totp": self.query_one("#edit-totp", Input).value.strip(),
            "notes": self.query_one("#edit-notes", TextArea).text,
            "folder_id": folder_id,
            "favorite": self.query_one("#edit-favorite", Checkbox).value,
            "reprompt": self.query_one("#edit-reprompt", Checkbox).value,
        }
        self.dismiss(payload)


# ------------------------------------------------------------------- confirm
class ConfirmScreen(ModalScreen[bool]):
    """Small yes/no confirmation dialog."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("n", "cancel", "No", show=False),
        Binding("y", "confirm", "Yes", show=False),
    ]

    def __init__(self, title: str, body: str, *, confirm_label: str = "Delete", danger: bool = True) -> None:
        super().__init__()
        self._title_text = title
        self._body_text = body
        self._confirm_label = confirm_label
        self._danger = danger

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self._title_text, id="confirm-title")
            yield Static(self._body_text, id="confirm-body")
            with Horizontal(id="confirm-buttons"):
                yield Button(
                    self._confirm_label,
                    variant="error" if self._danger else "primary",
                    id="confirm-yes",
                )
                yield Button("Cancel", variant="default", id="confirm-no")

    def on_mount(self) -> None:
        self.query_one("#confirm-no", Button).focus()

    @on(Button.Pressed, "#confirm-yes")
    def _yes(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#confirm-no")
    def _no(self) -> None:
        self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


# ----------------------------------------------------------------- generator
class GeneratorScreen(ModalScreen[str | None]):
    """Local password / passphrase generator (returns the chosen value)."""

    BINDINGS = [
        Binding("escape", "cancel", "Close", show=False),
        Binding("enter", "use", "Use", show=False),
        Binding("g", "regenerate", "Regenerate"),
        Binding("r", "reveal", "Reveal", show=False),
        Binding("c", "copy", "Copy", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="gen-box"):
            yield Static("Password generator", id="gen-title")
            with Horizontal(id="gen-controls"):
                yield Select(
                    [("Password", "password"), ("Passphrase", "passphrase")],
                    value="password",
                    allow_blank=False,
                    id="gen-mode",
                )
                yield Input(value="20", placeholder="length", id="gen-length")
                yield Input(
                    value="-",
                    placeholder="separator",
                    id="gen-separator",
                    tooltip="Passphrase word separator",
                )
            with Horizontal(id="gen-options"):
                yield Checkbox("Upper", compact=True, value=True, id="gen-upper")
                yield Checkbox("Lower", compact=True, value=True, id="gen-lower")
                yield Checkbox("Digits", compact=True, value=True, id="gen-digits")
                yield Checkbox("Symbols", compact=True, value=True, id="gen-symbols")
                yield Checkbox("Avoid ambiguous", compact=True, value=False, id="gen-ambiguous")
                yield Checkbox("Capitalize", compact=True, value=True, id="gen-capitalize")
                yield Checkbox("Number", compact=True, value=True, id="gen-number")
            yield Static("", id="gen-result")
            yield Static("", id="gen-strength")
            with Horizontal(id="gen-buttons"):
                yield Button("Use", variant="primary", id="gen-use")
                yield Button("Copy", variant="default", id="gen-copy")
                yield Button("Regenerate", variant="default", id="gen-regen")
                yield Button("Close", variant="default", id="gen-close")
            yield Static(
                f"enter use  {G.sep}  c copy  {G.sep}  r reveal  {G.sep}  "
                f"g regenerate  {G.sep}  esc close",
                id="gen-keys",
            )

    def on_mount(self) -> None:
        self._value = ""
        self._revealed = False
        self._update_mode_fields()
        self.action_regenerate()
        self.query_one("#gen-result").can_focus = False
        # Start on the Use button so Enter copies the value and closes, as
        # documented; Tab reaches the length / separator / option controls.
        self.query_one("#gen-use", Button).focus()

    def _mode(self) -> str:
        value = self.query_one("#gen-mode", Select).value
        return value if isinstance(value, str) else "password"

    def _update_mode_fields(self) -> None:
        """Show the passphrase separator only in passphrase mode."""
        try:
            self.query_one("#gen-separator", Input).display = self._mode() == "passphrase"
        except Exception:
            pass

    def _set_error(self, message: str) -> None:
        strength = self.query_one("#gen-strength", Static)
        strength.update(Text(message, style=f"bold {c('#f7768e')}"))

    def action_regenerate(self) -> None:
        mode = self._mode()
        length_field = self.query_one("#gen-length", Input)
        raw_length = length_field.value.strip()
        try:
            number = int(raw_length)
        except ValueError:
            number = 20 if mode == "password" else 5
        if mode == "password":
            number = max(8, min(128, number))
            if raw_length != str(number):
                length_field.value = str(number)
            try:
                value = generate_password(
                    number,
                    uppercase=self.query_one("#gen-upper", Checkbox).value,
                    lowercase=self.query_one("#gen-lower", Checkbox).value,
                    digits=self.query_one("#gen-digits", Checkbox).value,
                    symbols=self.query_one("#gen-symbols", Checkbox).value,
                    avoid_ambiguous=self.query_one("#gen-ambiguous", Checkbox).value,
                )
            except ValueError as exc:
                # e.g. every character class was unchecked: keep the screen
                # usable instead of crashing the modal.
                self._value = ""
                self.query_one("#gen-result", Static).update(
                    Text("(nothing generated)", style=f"italic {c('#6c7292')}")
                )
                self._set_error(f"{exc} - enable at least one character type")
                return
        else:
            number = max(3, min(12, number))
            if raw_length != str(number):
                length_field.value = str(number)
            separator = self.query_one("#gen-separator", Input).value
            value = generate_passphrase(
                words=number,
                separator=separator,
                capitalize=self.query_one("#gen-capitalize", Checkbox).value,
                include_number=self.query_one("#gen-number", Checkbox).value,
            )
        self._value = value
        self._revealed = False
        self._paint()

    def _paint(self) -> None:
        value = getattr(self, "_value", "")
        shown = value if self._revealed else G.bullets
        result = self.query_one("#gen-result", Static)
        result.update(Text(shown, style=f"bold {c('#9ece6a')}"))
        score, label, bits = password_strength(value)
        colors = [c("#f7768e"), c("#e0af68"), c("#e0af68"), c("#9ece6a"), c("#9ece6a")]
        line = Text()
        line.append(f"{label}", style=f"bold {colors[score]}")
        line.append(f"   {G.sep}   ~{bits:.0f} bits entropy", style=c("#6c7292"))
        line.append(
            f"   {G.sep}   {'hidden' if not self._revealed else 'visible'}",
            style=c("#6c7292"),
        )
        self.query_one("#gen-strength", Static).update(line)

    @on(Select.Changed, "#gen-mode")
    def _mode_changed(self, event: Select.Changed) -> None:
        mode = self._mode()
        self._update_mode_fields()
        length_field = self.query_one("#gen-length", Input)
        length_field.value = "20" if mode == "password" else "5"
        self.action_regenerate()

    @on(Checkbox.Changed, "#gen-upper")
    @on(Checkbox.Changed, "#gen-lower")
    @on(Checkbox.Changed, "#gen-digits")
    @on(Checkbox.Changed, "#gen-symbols")
    @on(Checkbox.Changed, "#gen-ambiguous")
    @on(Checkbox.Changed, "#gen-capitalize")
    @on(Checkbox.Changed, "#gen-number")
    def _option_changed(self, event: Checkbox.Changed) -> None:
        # Regenerate even after an error state (when _value is empty), so
        # re-enabling a character class immediately recovers a valid password.
        if hasattr(self, "_value"):
            self.action_regenerate()

    @on(Input.Submitted, "#gen-length")
    @on(Input.Submitted, "#gen-separator")
    def _length_submitted(self, event: Input.Submitted) -> None:
        self.action_regenerate()

    @on(Input.Changed, "#gen-separator")
    def _separator_changed(self, event: Input.Changed) -> None:
        if self._mode() == "passphrase" and getattr(self, "_value", ""):
            self.action_regenerate()

    @on(Button.Pressed, "#gen-regen")
    def _regen_clicked(self) -> None:
        self.action_regenerate()

    @on(Button.Pressed, "#gen-use")
    def _use_clicked(self) -> None:
        self.action_use()

    @on(Button.Pressed, "#gen-copy")
    def _copy_clicked(self) -> None:
        self.action_copy()

    @on(Button.Pressed, "#gen-close")
    def _close_clicked(self) -> None:
        self.action_cancel()

    def action_reveal(self) -> None:
        self._revealed = not getattr(self, "_revealed", False)
        self._paint()

    def action_use(self) -> None:
        if getattr(self, "_value", ""):
            self.dismiss(self._value)

    def action_copy(self) -> None:
        value = getattr(self, "_value", "")
        if not value:
            return
        app = self.app
        helper = getattr(app, "copy_with_clear", None)
        if callable(helper):
            helper(value, "generated value")
        else:
            copy_text(app, value)
            app.notify("generated value copied to clipboard")

    def action_cancel(self) -> None:
        self.dismiss(None)
