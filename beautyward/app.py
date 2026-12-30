"""The beautyWard application: a TUI around ``bw list items``."""

from __future__ import annotations

import os
import threading
from copy import deepcopy
import time
from datetime import datetime, timezone
from typing import Any, Iterable

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Footer, Input, OptionList, Static

from textual.theme import Theme

from .config import Config, load_config
from .demo import demo_archive_items, demo_folders, demo_items
from .glyphs import G, set_ascii
from .health import HealthReport, analyze
from .models import Folder, Item, parse_folders, parse_items
from .screens import (
    ConfirmScreen,
    ErrorScreen,
    GeneratorScreen,
    HealthScreen,
    ItemEditScreen,
    ItemScreen,
    PaletteScreen,
    UnlockScreen,
)
from .search import build_index, filter_items, parse_query
from .themes import PALETTES, c, css_variables, set_theme
from .util import clear_text, click_style, copy_text
from .vault import (
    BwClient,
    BwError,
    BwLocked,
    BwNetworkError,
    BwUnauthenticated,
    is_network_error,
    make_client,
)
from .widgets import Filter, PreviewPane, Sidebar, StatusBar, VaultHeader

SORTS = ("name", "type", "recent")
DEFAULT_SYNC_INTERVAL = 30.0
PREVIEW_AUTO_WIDTH = 160


def _vault_fingerprint(
    raw_items: list[dict[str, Any]],
    raw_folders: list[dict[str, Any]],
    raw_archive: list[dict[str, Any]] | None = None,
) -> tuple[Any, ...]:
    """Cheap signature of the vault contents, used to skip no-op refreshes."""
    def _item_sig(raw: Any) -> tuple[Any, ...]:
        if not isinstance(raw, dict):
            return ()
        login = raw.get("login") or {}
        return (
            str(raw.get("id", "")),
            raw.get("revisionDate") or "",
            raw.get("deletedDate") or "",
            raw.get("archivedDate") or "",
            raw.get("folderId"),
            bool(raw.get("favorite", False)),
            raw.get("type"),
            raw.get("name") or "",
            raw.get("notes") or "",
            login.get("username") or "",
            login.get("password") or "",
            login.get("totp") or "",
        )

    items = tuple(_item_sig(raw) for raw in raw_items)
    archived = tuple(_item_sig(raw) for raw in (raw_archive or []))
    folders = tuple(
        (str(f.get("id", "")), f.get("name") or "")
        for f in raw_folders
        if isinstance(f, dict)
    )
    return (items, folders, archived)

COLUMNS: tuple[tuple[str, int], ...] = (
    ("", 2),
    ("TYPE", 9),
    ("NAME", 32),
    ("USER / DETAIL", 26),
    ("URL / EXTRA", 28),
    ("FOLDER", 16),
)


class ItemsTable(DataTable):
    """The item list; re-flows its columns when the terminal is resized."""

    def on_resize(self, event) -> None:  # noqa: D102
        app = self.app
        if hasattr(app, "reflow"):
            app.call_later(app.reflow)


class BeautyWard(App):
    """Browse a Bitwarden vault without leaving the terminal."""

    CSS_PATH = "beautyward.css"
    TITLE = "beautyWard"
    SUB_TITLE = "bitwarden vault"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("/", "focus_search", "Search", key_display="/"),
        Binding("escape", "escape", "Clear", show=False),
        Binding("f", "filter_favorites", "Favorites"),
        Binding("r", "reload", "Reload"),
        Binding("s", "sync", "Sync"),
        Binding("o", "cycle_sort", "Sort"),
        Binding("h", "health", "Health"),
        Binding("ctrl+p", "palette", "Quick open"),
        Binding("v", "toggle_preview", "Preview", show=False),
        Binding("l", "lock", "Lock", show=False),
        Binding("a", "add_item", "Add", show=False),
        Binding("e", "edit_item", "Edit", show=False),
        Binding("d", "delete_item", "Delete", show=False),
        Binding("delete", "delete_item", "Delete", show=False),
        Binding("u", "restore_item", "Restore", show=False),
        Binding("b", "archive_item", "Archive", show=False),
        Binding("g", "generator", "Generate", show=False),
        Binding("y", "copy_username", "Copy user", show=False),
        Binding("p", "copy_password", "Copy pass", show=False),
        Binding("t", "copy_totp", "Copy 2FA", show=False),
        Binding("enter", "open_item", "Open", show=False),
        Binding("tab", "cycle_focus(1)", "Next field", show=False),
        Binding("shift+tab", "cycle_focus(-1)", "Prev field", show=False),
        Binding("1", "quick_filter('all')", "All", show=False),
        Binding("2", "quick_filter('favorites')", "Favorites", show=False),
        Binding("3", "quick_filter('type:login')", "Logins", show=False),
        Binding("4", "quick_filter('type:note')", "Notes", show=False),
        Binding("5", "quick_filter('type:card')", "Cards", show=False),
        Binding("6", "quick_filter('type:identity')", "Identities", show=False),
        Binding("7", "quick_filter('archive')", "Archive", show=False),
    ]

    def __init__(
        self,
        *,
        demo: bool = False,
        session: str = "",
        bw_bin: str | None = None,
        email: str = "",
        sync_interval: float | None = None,
        config: Config | None = None,
    ) -> None:
        cfg = config or load_config()
        self.config = cfg
        self.theme_name = cfg.theme
        set_theme(self.theme_name)
        set_ascii(cfg.ascii_glyphs)
        super().__init__()
        for _name, _pal in PALETTES.items():
            self.register_theme(
                Theme(
                    name=_name,
                    primary=_pal["accent"],
                    secondary=_pal["cyan"],
                    warning=_pal["yellow"],
                    error=_pal["red"],
                    success=_pal["green"],
                    accent=_pal["accent"],
                    foreground=_pal["fg"],
                    background=_pal["bg"],
                    surface=_pal["panel"],
                    panel=_pal["panel-2"],
                    dark=True,
                )
            )
        self.theme = self.theme_name

        self.demo = demo
        self.session = session
        self.email = email
        self.client: BwClient | None = None
        self._bw_bin = bw_bin
        if sync_interval is None:
            sync_interval = cfg.sync_interval
        self.sync_interval = sync_interval
        self.backend = cfg.backend
        self.readonly = cfg.readonly
        self.preview_mode = cfg.preview
        self.auto_lock_minutes = cfg.auto_lock_minutes
        self.clipboard_clear_seconds = cfg.clipboard_clear_seconds

        self.items: list[Item] = []
        self.archive_items: list[Item] = []
        self.trash_items: list[Item] = []
        self.folders: list[Folder] = []
        self.health: HealthReport = analyze([])
        self._health_ids: dict[str, set[str]] = {}
        self._search_index = None
        self._search_index_key: tuple[Any, ...] | None = None
        self.filter = Filter("all", "all", "All items", color=c("#7aa2f7"))
        self.search_text = ""
        self.sort_mode = "name"
        self._selected_id: str | None = None
        self._archive_loaded = False
        self._archive_available = False
        self._archive_loading = False
        self._archive_seq = 0
        self._trash_loaded = False
        self._columns_ready = False
        self._vault_ready = False
        self._widths: list[int] = [1, 6, 26, 20, 18, 12]

        # raw data kept for editing / restoring items
        self._raw_items: list[dict[str, Any]] = []
        self._raw_folders: list[dict[str, Any]] = []
        self._archive_raw_items: list[dict[str, Any]] = []
        self._trash_raw_items: list[dict[str, Any]] = []
        self._raw_by_id: dict[str, dict[str, Any]] = {}
        self._demo_raw_items: list[dict[str, Any]] = demo_items()
        self._demo_raw_folders: list[dict[str, Any]] = demo_folders()
        self._demo_archive_raw: list[dict[str, Any]] = demo_archive_items()
        self._demo_trash_raw: list[dict[str, Any]] = []
        self._demo_counter = 0

        # timers / clipboard / auto-lock
        self._clipboard_token = 0
        self._clipboard_timer = None
        self._last_activity = time.monotonic()
        self._auto_lock_timer = None
        self._preview_visible = False
        self._preview_forced: bool | None = None
        self._timeout_ticks = 0

        # sync state
        self.last_sync = ""
        self._sync_state = ""
        self._syncing = False
        self._auto_sync_timer = None
        self._vault_lock = threading.Lock()
        # serialises archive reads/mutations without blocking active-vault
        # refreshes on a slow archived-items query
        self._archive_lock = threading.Lock()
        self._vault_fingerprint: tuple[Any, ...] | None = None
        self._active_fingerprint: tuple[Any, ...] | None = None
        self._pending_sync: tuple[Any, ...] | None = None
        self._status_known = False
        # early unlock prompt shown before the slow `bw unlock --check` probe
        self._early_unlock_active = False
        self._suppress_unlock_exit = False
        self._exiting = False

        # rendering / search caches (kept in sync with what is on screen)
        self._by_id: dict[str, Item] = {}
        self._visible_items: list[Item] = []
        self._rendered_ids: list[str] = []
        self._row_cache: dict[str, tuple[tuple[int, ...], list[Text]]] = {}
        self._force_rebuild = False
        self._search_timer = None

        self._apply_key_overrides()

    def _apply_key_overrides(self) -> None:
        """Apply configured per-action key changes (``[keys]``)."""
        for action, new_key in (self.config.keys or {}).items():
            if not new_key:
                continue
            target = action.removeprefix("app.").strip()
            moved: list[Binding] = []
            for key, bindings in list(self._bindings.key_to_bindings.items()):
                remaining = []
                for binding in bindings:
                    if binding.action.removeprefix("app.") == target:
                        moved.append(binding.with_key(new_key))
                    else:
                        remaining.append(binding)
                if remaining:
                    self._bindings.key_to_bindings[key] = remaining
                else:
                    del self._bindings.key_to_bindings[key]
            for binding in moved:
                self._bindings.key_to_bindings.setdefault(new_key, []).append(binding)

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return css_variables(self.theme_name)

    @staticmethod
    def _sync_interval_from_env() -> float:
        raw = os.environ.get("BEAW_SYNC_INTERVAL", "").strip().lower()
        if not raw:
            return DEFAULT_SYNC_INTERVAL
        if raw in ("off", "none", "false", "no"):
            return 0.0
        try:
            return max(0.0, float(raw))
        except ValueError:
            return DEFAULT_SYNC_INTERVAL

    # --------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        with Vertical(id="topbar"):
            yield VaultHeader(id="header")
            with Horizontal(id="toolbar"):
                yield Input(
                    placeholder="search name, user, url, notes…   ( / )",
                    id="search",
                )
                yield Static("loading vault…", id="quickstats")
        with Horizontal(id="body"):
            yield Sidebar(id="sidebar")
            with Vertical(id="table-wrap"):
                yield ItemsTable(
                    id="items",
                    cursor_type="row",
                    zebra_stripes=True,
                )
            yield PreviewPane(id="preview", classes="hidden")
        with Vertical(id="bottombar"):
            yield StatusBar(id="statusbar")
            yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.query_one("#sidebar", Sidebar).can_focus = True
        self.query_one("#items", DataTable).focus()
        self._update_preview_visibility()
        if self.sync_interval and self.sync_interval > 0:
            self._auto_sync_timer = self.set_interval(
                self.sync_interval, self._auto_sync_tick
            )
        if self.auto_lock_minutes and self.auto_lock_minutes > 0:
            interval = max(0.05, min(5.0, self.auto_lock_minutes * 60 / 4))
            self._auto_lock_timer = self.set_interval(interval, self._check_auto_lock)
        self._last_activity = time.monotonic()
        self._bootstrap()

    # ------------------------------------------------------------ activity
    def _touch_activity(self) -> None:
        self._last_activity = time.monotonic()

    def on_key(self, event: events.Key) -> None:
        self._touch_activity()

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._touch_activity()

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._touch_activity()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._touch_activity()

    def on_resize(self, event) -> None:  # noqa: D102
        self._update_preview_visibility()

    def on_screen_resume(self, event) -> None:  # noqa: D102
        self.call_later(self._check_auto_lock)

    def on_app_focus(self, event: events.AppFocus) -> None:
        """Catch up with Bitwarden as soon as the terminal gets focus back."""
        self._request_auto_sync("focus")

    # ----------------------------------------------------------- data flow
    def _bootstrap(self) -> None:
        # Show the master-password prompt immediately instead of waiting for
        # the `bw unlock --check` subprocess to come back.  The auth probe
        # keeps running in the background and replaces the prompt with the
        # proper error/login screen if the account really is unavailable.
        if not self.demo and not self.session and self.client is None:
            try:
                self._ensure_client()
            except BwError:
                pass
        if not self.demo and not self.session and self.client is not None:
            self._show_unlock_early()
        self._load_vault()

    def _ensure_client(self) -> BwClient:
        if self.client is not None:
            return self.client
        client = make_client(
            self.config.backend,
            bw_bin=self._bw_bin,
            serve_url=self.config.serve_url,
        )
        self.client = client
        return client

    def _show_unlock_early(self) -> None:
        client = self.client
        if client is None:
            return
        if not self.email:
            quick_email = getattr(client, "quick_email", None)
            if callable(quick_email):
                try:
                    self.email = quick_email() or ""
                except Exception:  # noqa: BLE001 - cosmetic only
                    pass
        self._push_unlock(
            self.email,
            "a session key is required to read this vault",
            early=True,
        )

    def _push_unlock(self, email: str, hint: str = "", *, early: bool = False) -> None:
        if email:
            self.email = email
        if early:
            self._early_unlock_active = True

        def handler(result: str | None) -> None:
            self._early_unlock_active = False
            if self._suppress_unlock_exit:
                self._suppress_unlock_exit = False
                return
            if result:
                self.session = result
                self._last_activity = time.monotonic()
                self._load_vault()
            else:
                self._exiting = True
                self.exit(0)

        self.push_screen(UnlockScreen(self.email, hint=hint), handler)

    @staticmethod
    def _fetch_archive(
        client: Any, session: str
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch only archived items; failure simply means unavailable."""
        lister = getattr(client, "list_items", None)
        if callable(lister):
            try:
                found = lister(session, archived=True)
            except TypeError:
                found = None
            except Exception:  # noqa: BLE001 - optional premium feature
                return [], False
            else:
                return (
                    [
                        raw
                        for raw in found
                        if isinstance(raw, dict) and raw.get("archivedDate")
                    ],
                    True,
                )
        full = getattr(client, "fetch_vault_with_archive", None)
        if callable(full):
            try:
                _items, _folders, _status, raw_archive, ok = full(session)
            except Exception:  # noqa: BLE001 - optional premium feature
                return [], False
            return list(raw_archive or []), bool(ok)
        return [], False

    @work(thread=True, exclusive=True, group="archive")
    def _load_archive(self) -> None:
        """Refresh archived items in the background (never blocks the vault)."""
        if self.demo:
            return
        client = self.client
        session = self.session
        if client is None or not session:
            return
        self._archive_seq += 1
        seq = self._archive_seq
        self._archive_loading = True
        try:
            with self._archive_lock:
                raw_archive, archive_ok = self._fetch_archive(client, session)
        except Exception:  # noqa: BLE001 - optional feature must not break load
            raw_archive, archive_ok = [], False
        finally:
            self._archive_loading = False
        if self.session != session or self.demo or seq != self._archive_seq:
            return
        self.call_from_thread(
            self._apply_archive, raw_archive, archive_ok, seq
        )

    def _apply_archive(
        self,
        raw_archive: list[dict[str, Any]],
        archive_ok: bool,
        seq: int | None = None,
    ) -> None:
        if seq is not None and seq != self._archive_seq:
            return
        cleaned = [
            raw
            for raw in raw_archive
            if isinstance(raw, dict) and raw.get("archivedDate")
        ]
        previous = self._vault_fingerprint
        was_loaded = self._archive_loaded
        was_available = self._archive_available
        self._archive_raw_items = list(cleaned)
        self._archive_available = bool(archive_ok)
        self._archive_loaded = True
        new_fp = _vault_fingerprint(
            self._raw_items, self._raw_folders, self._archive_raw_items
        )
        changed = (
            not was_loaded
            or previous != new_fp
            or was_available != self._archive_available
        )
        self._vault_fingerprint = new_fp
        if not was_loaded or previous != new_fp:
            self.archive_items = parse_items(self._archive_raw_items, self.folders)
            self._search_index = None
            self._search_index_key = None
            self._by_id = {item.id: item for item in self.items}
            for item in self.items:
                self._by_id.setdefault(item.id, item)
            for item in self.archive_items:
                self._by_id.setdefault(item.id, item)
            for item in self.trash_items:
                self._by_id.setdefault(item.id, item)
            for raw in self._archive_raw_items:
                if isinstance(raw, dict) and raw.get("id"):
                    self._raw_by_id[str(raw["id"])] = raw
        try:
            self.query_one("#sidebar", Sidebar).update_counts(self._counts())
        except Exception:
            pass
        if changed and self._vault_ready:
            if self.filter.kind == "archive":
                self._row_cache.clear()
                self._force_rebuild = True
                self._apply()
                if not self.demo and not self._archive_available:
                    self.notify(
                        "archive requires Bitwarden Premium and the archive "
                        "feature flag",
                        severity="warning",
                    )
            else:
                self._update_preview()

    @staticmethod
    def _fetch_vault(
        client: Any,
        session: str,
        *,
        include_status: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Any]:
        """Fetch items + folders through *client* (parallel when supported)."""
        fetch = getattr(client, "fetch_vault", None)
        if callable(fetch):
            return fetch(session, include_status=include_status)
        if include_status:
            status = client.status()
            return client.list_items(session), client.list_folders(session), status
        return client.list_items(session), client.list_folders(session), None

    @staticmethod
    def _fetch_vault_full(
        client: Any,
        session: str,
        *,
        include_status: bool = False,
    ) -> tuple[
        list[dict[str, Any]],
        list[dict[str, Any]],
        Any,
        list[dict[str, Any]],
        bool,
    ]:
        """Fetch items, folders, optional status and archived items."""
        fetch = getattr(client, "fetch_vault_with_archive", None)
        if callable(fetch):
            return fetch(session, include_status=include_status)
        raw_items, raw_folders, status = BeautyWard._fetch_vault(
            client, session, include_status=include_status
        )
        raw_archive: list[dict[str, Any]] = []
        archive_ok = False
        lister = getattr(client, "list_items", None)
        if callable(lister):
            try:
                found = lister(session, archived=True)
            except TypeError:
                found = []
            except BwError:
                found = []
            else:
                archive_ok = True
                raw_archive = [
                    raw
                    for raw in found
                    if isinstance(raw, dict) and raw.get("archivedDate")
                ]
        return raw_items, raw_folders, status, raw_archive, archive_ok

    @work(thread=True, exclusive=True, group="bootstrap")
    def _load_vault(self) -> None:
        """Fetch folders + items in a worker thread."""
        if self.demo:
            self.call_from_thread(self._apply_demo)
            return

        try:
            client = self._ensure_client()
        except BwError as exc:
            self.call_from_thread(self._fatal, "Bitwarden CLI not found", str(exc))
            return

        session = self.session
        for attempt in (1, 2):  # the API is occasionally flaky -> one retry
            try:
                if session:
                    # Never block on `bw status` here: it waits for the server
                    # config fetch (~2s) while items/folders are ready much
                    # sooner.  The serve backend reports status cheaply, so it
                    # is fetched in the same parallel batch.  Archived items
                    # are refreshed separately in the background so a slow or
                    # unavailable archive never delays showing the vault.
                    need_status = bool(
                        getattr(client, "status_is_fast", False)
                    ) and not (self._status_known and self.email)
                    with self._vault_lock:
                        raw_items, raw_folders, status = self._fetch_vault(
                            client, session, include_status=need_status
                        )
                    if status is not None:
                        self._status_known = True
                else:
                    # `unlock --check` answers locked/not-logged-in in a
                    # fraction of the time `bw status` needs.
                    state = ""
                    probe = getattr(client, "quick_state", None)
                    if callable(probe):
                        try:
                            state = probe() or ""
                        except BwError:
                            state = ""
                    if self.session or self._exiting:
                        return
                    if state == "unauthenticated":
                        self.call_from_thread(
                            self._fatal,
                            "Not logged in",
                            "run 'bw login' in another terminal first, then restart beaw",
                            can_retry=True,
                        )
                        return
                    if not self.email:
                        quick_email = getattr(client, "quick_email", None)
                        if callable(quick_email):
                            try:
                                self.email = quick_email() or ""
                            except Exception:  # noqa: BLE001 - cosmetic only
                                pass
                    if state in ("locked", "unlocked"):
                        self._status_known = True
                        if state == "unlocked":
                            # Key may be cached by bw auto-unlock: try reading
                            # the vault with an empty session first?  Safer to
                            # ask for a session key as before.
                            pass
                        self.call_from_thread(
                            self._ask_unlock,
                            self.email,
                            "a session key is required to read this vault",
                        )
                        return
                    status = client.status()
                    self._status_known = True
                    raw_items, raw_folders = [], []
            except BwUnauthenticated as exc:
                if self.session != session:
                    return
                self.call_from_thread(
                    self._fatal, "Session expired", str(exc), can_retry=True
                )
                return
            except BwNetworkError as exc:
                if self.session != session:
                    return
                if attempt == 1:
                    time.sleep(1.5)
                    continue
                # no point asking for the password again - bw cannot reach the server
                self.call_from_thread(self._network_fatal, exc)
                return
            except BwLocked as exc:
                if self.session != session:
                    return
                first = (str(exc).splitlines() or ["the vault is locked"])[0]
                self.call_from_thread(
                    self._ask_unlock,
                    self.email,
                    f"{first[:80]} - enter your master password to continue",
                )
                return
            except BwError as exc:
                if self.session != session:
                    return
                # likely an invalid/expired session key -> ask for the password
                first = (str(exc).splitlines() or ["invalid session"])[0]
                self.call_from_thread(
                    self._ask_unlock, self.email, f"rejected session: {first[:100]}"
                )
                return
            except Exception as exc:  # pragma: no cover - defensive
                if self.session != session:
                    return
                self.call_from_thread(self._fatal, "Unexpected error", repr(exc))
                return

            if self.session != session:
                return
            if status is not None:
                if status.email:
                    self.email = status.email
                if status.last_sync:
                    self.last_sync = status.last_sync
            elif session and not self.email:
                quick_email = getattr(client, "quick_email", None)
                if callable(quick_email):
                    try:
                        self.email = quick_email() or ""
                    except Exception:  # noqa: BLE001 - cosmetic only
                        pass
            last_sync = status.last_sync if status is not None else ""
            if not session:
                if status is not None and status.state == "unauthenticated":
                    self.call_from_thread(
                        self._fatal,
                        "Not logged in",
                        "run 'bw login' in another terminal first, then restart beaw",
                        can_retry=True,
                    )
                    return
                self.call_from_thread(
                    self._ask_unlock,
                    status.email if status is not None else self.email,
                    "a session key is required to read this vault",
                )
                return

            self.call_from_thread(
                self._apply_vault,
                raw_items,
                raw_folders,
                session,
                last_sync,
                True,
                None,
                True,
                # the startup sync that follows loads archived items once,
                # unless this client has no sync support at all
                not callable(getattr(client, "sync", None)),
            )
            return

    @work(thread=True, exclusive=True, group="trash")
    def _load_trash(self) -> None:
        if self.demo:
            self.call_from_thread(self._apply_trash, list(self._demo_trash_raw))
            return
        client = self.client
        if client is None or not self.session:
            return
        try:
            with self._vault_lock:
                raw = client.list_items(self.session, trash=True)
        except BwError as exc:
            self.call_from_thread(
                self.notify,
                f"trash unavailable: {self._short_error(exc)}",
                severity="error",
            )
            return
        self.call_from_thread(self._apply_trash, raw)

    @work(thread=True, exclusive=True, group="reload")
    def _reload(self) -> None:
        if self.demo:
            self.call_from_thread(self._apply_demo)
            return
        client = self.client
        if client is None or not self.session:
            self.call_from_thread(self._ask_unlock, self.email, "no active session")
            return
        for attempt in (1, 2):  # one automatic retry on a network blip
            try:
                need_status = bool(
                    getattr(client, "status_is_fast", False)
                ) and not (self._status_known and self.email)
                with self._vault_lock:
                    raw_items, raw_folders, status = self._fetch_vault(
                        client, self.session, include_status=need_status
                    )
                if status is not None:
                    if status.email:
                        self.email = status.email
                    if status.last_sync:
                        self.last_sync = status.last_sync
                    self._status_known = True
            except BwNetworkError as exc:
                if attempt == 1:
                    time.sleep(1.5)
                    continue
                self.call_from_thread(self._set_busy, False)
                self.call_from_thread(self._network_fatal, exc)
                return
            except BwLocked as exc:
                first = (str(exc).splitlines() or ["the vault is locked"])[0]
                self.call_from_thread(self._set_busy, False)
                self.call_from_thread(
                    self._ask_unlock,
                    self.email,
                    f"{first[:80]} - enter your master password to continue",
                )
                return
            except BwError as exc:
                self.call_from_thread(self._set_busy, False)
                self.call_from_thread(
                    self._ask_unlock, self.email, self._short_error(exc)
                )
                return

            self.call_from_thread(
                self._apply_vault,
                raw_items,
                raw_folders,
                self.session,
                self.last_sync,
                False,
                None,
                True,
            )
            return

    # ------------------------------------------------------------ auto sync
    def _auto_sync_tick(self) -> None:
        self._request_auto_sync("auto")

    def _request_auto_sync(self, reason: str) -> None:
        if not self._vault_ready or self.demo or self._syncing:
            return
        if self.client is None or not self.session or len(self.screen_stack) > 1:
            return
        self.request_sync(reason)

    def request_sync(self, reason: str = "manual") -> None:
        """Start a background ``bw sync`` + refresh unless one is running."""
        if self.demo:
            if reason == "manual":
                self.notify("demo vault cannot be synced", severity="warning")
            return
        client = self.client
        if client is None or not self.session:
            if reason == "manual":
                self.notify("vault is not unlocked", severity="warning")
            return
        if self._syncing:
            if reason == "manual":
                self.notify("already syncing…")
            return
        if not callable(getattr(client, "sync", None)):
            if reason == "manual":
                self.notify("sync is not supported by this client", severity="warning")
            return
        self._syncing = True
        self._set_sync_state("syncing")
        if reason == "manual":
            self.notify("syncing with the server…")
        self._sync_worker(reason)

    @work(thread=True, exclusive=True, group="sync")
    def _sync_worker(self, reason: str) -> None:
        client = self.client
        session = self.session
        if client is None or not session:
            self.call_from_thread(
                self._sync_failed, reason, BwError("no active session")
            )
            return
        try:
            with self._vault_lock:
                client.sync(session)
                raw_items, raw_folders, _status = self._fetch_vault(
                    client, session
                )
        except Exception as exc:  # noqa: BLE001 - reported to the UI below
            self.call_from_thread(self._sync_failed, reason, exc)
            return
        self.call_from_thread(
            self._sync_succeeded,
            reason,
            raw_items,
            raw_folders,
            None,
            True,
        )

    def _sync_succeeded(
        self,
        reason: str,
        raw_items: list[dict[str, Any]],
        raw_folders: list[dict[str, Any]],
        raw_archive: list[dict[str, Any]] | None = None,
        archive_ok: bool = True,
    ) -> None:
        self._syncing = False
        if not self.demo and not self.session:
            return
        now = datetime.now(timezone.utc).isoformat()
        self.last_sync = now
        active_fp = _vault_fingerprint(raw_items, raw_folders, [])
        changed = active_fp != self._active_fingerprint
        if changed and len(self.screen_stack) > 1:
            # a modal is open; apply the update when it closes
            self._pending_sync = (
                reason,
                raw_items,
                raw_folders,
                now,
                raw_archive,
                archive_ok,
            )
            self._sync_state = "synced"
            if self.session:
                # archived items may have changed even while the modal is up
                self.call_later(self._load_archive)
            return
        if changed:
            self._apply_vault(
                raw_items,
                raw_folders,
                self.session,
                now,
                False,
                raw_archive,
                archive_ok,
                refresh_archive=False,
            )
        if self.session:
            # a single background refresh covers both changed active items
            # and archive-only changes from the sync
            self.call_later(self._load_archive)
        self._set_sync_state("synced")
        if reason == "manual":
            self.notify("vault synced" + (" · updated" if changed else ""))
        elif changed:
            self.notify("vault updated from Bitwarden")

    def _flush_pending_sync(self) -> None:
        pending = self._pending_sync
        if pending is None or len(self.screen_stack) > 1:
            return
        if not self.demo and not self.session:
            self._pending_sync = None
            return
        self._pending_sync = None
        if len(pending) == 4:
            _reason, raw_items, raw_folders, now = pending
            raw_archive, archive_ok = None, True
        else:
            _reason, raw_items, raw_folders, now, raw_archive, archive_ok = pending
        changed = self._apply_vault(
            raw_items,
            raw_folders,
            self.session,
            now,
            False,
            raw_archive,
            archive_ok,
            refresh_archive=False,
        )
        self._set_sync_state("synced")
        if changed:
            self.notify("vault updated from Bitwarden")

    def _sync_failed(self, reason: str, exc: BaseException) -> None:
        self._syncing = False
        if isinstance(exc, (BwLocked, BwUnauthenticated)):
            state = "locked"
        elif isinstance(exc, BwNetworkError) or is_network_error(str(exc)):
            state = "offline"
        else:
            state = "error"
        self._set_sync_state(state)
        if (
            self.session
            and not self._archive_loaded
            and state in ("offline", "error")
        ):
            # initial startup sync failed; still try loading archived items
            # (they may be available locally) so the Archive view works
            self.call_later(self._load_archive)
        if len(self.screen_stack) > 1:
            return
        if reason == "manual":
            self.notify(
                f"sync failed: {self._short_error(exc)}", severity="error"
            )
        elif state == "locked":
            self.notify(
                "vault session expired - press r to unlock again",
                severity="warning",
            )

    def _set_sync_state(self, state: str) -> None:
        self._sync_state = state
        if self._vault_ready and len(self.screen_stack) <= 1:
            self._update_header()

    def _update_header(self) -> None:
        state = "demo" if self.demo else ("unlocked" if self.session else "locked")
        self.query_one("#header", VaultHeader).set_info(
            email=self.email,
            items=len(self.items),
            folders=len(self.folders),
            state=state,
            demo=self.demo,
            sync_state="" if self.demo else self._sync_state,
            last_sync=self.last_sync,
            readonly=self.readonly,
            backend=self.backend,
        )

    # --------------------------------------------------------- state setters
    def _set_busy(self, busy: bool) -> None:
        if busy:
            self.query_one("#quickstats", Static).update(
                Text("working…", style=f"italic {c('#7aa2f7')}")
            )
        elif self._vault_ready:
            self._render_stats(len(self._visible_items))

    def _apply_demo(self) -> None:
        raw_items, raw_folders = self._demo_raw_items, self._demo_raw_folders
        self._raw_items = raw_items
        self._raw_folders = raw_folders
        self._archive_raw_items = self._demo_archive_raw
        self._archive_loaded = True
        self._archive_available = True
        self._archive_loading = False
        folders = parse_folders(raw_folders)
        active_raw = [r for r in raw_items if not r.get("archivedDate")]
        self.items = parse_items(active_raw, folders)
        self.folders = folders
        self._vault_fingerprint = None
        self._active_fingerprint = _vault_fingerprint(active_raw, raw_folders, [])
        self._sync_state = ""
        self._syncing = False
        self._row_cache.clear()
        self._force_rebuild = True
        self._finish_load(demo=True, initial=True, notify=False)

    def _apply_trash(self, raw_items: list[dict[str, Any]]) -> None:
        self._trash_raw_items = list(raw_items)
        self.trash_items = parse_items(raw_items, self.folders)
        self._search_index = None
        self._search_index_key = None
        self._trash_loaded = True
        for item in self.trash_items:
            self._by_id[item.id] = item
        for raw in raw_items:
            if isinstance(raw, dict) and raw.get("id"):
                self._raw_by_id[str(raw["id"])] = raw
        if self.filter.kind == "trash":
            self._row_cache.clear()
            self._force_rebuild = True
        self.query_one("#sidebar", Sidebar).update_counts(self._counts())
        self._apply()

    def _apply_vault(
        self,
        raw_items: list[dict[str, Any]],
        raw_folders: list[dict[str, Any]],
        session: str,
        last_sync: str = "",
        initial: bool = False,
        raw_archive: list[dict[str, Any]] | None = None,
        archive_ok: bool = True,
        refresh_archive: bool = True,
    ) -> bool:
        self.session = session or self.session
        if last_sync:
            self.last_sync = last_sync
        active_fp = _vault_fingerprint(raw_items, raw_folders, [])
        fingerprint = (
            _vault_fingerprint(raw_items, raw_folders, raw_archive)
            if raw_archive is not None
            else _vault_fingerprint(
                raw_items, raw_folders, self._archive_raw_items
            )
        )
        if (
            not initial
            and self._vault_ready
            and active_fp == self._active_fingerprint
            and (raw_archive is None or fingerprint == self._vault_fingerprint)
        ):
            self._update_header()
            self._set_busy(False)
            return False
        self._active_fingerprint = active_fp
        self._vault_fingerprint = fingerprint
        self._raw_items = list(raw_items)
        self._raw_folders = list(raw_folders)
        if raw_archive is not None:
            self._archive_raw_items = [
                r for r in raw_archive if isinstance(r, dict) and r.get("archivedDate")
            ]
            self._archive_available = bool(archive_ok)
            self._archive_loaded = True
        folders = parse_folders(raw_folders)
        self.folders = folders
        self.items = parse_items(raw_items, folders)
        self._row_cache.clear()
        self._force_rebuild = True
        self._finish_load(demo=False, initial=initial)
        if raw_archive is None and self.session and refresh_archive:
            # archived items load in the background, after the table is usable
            self.call_later(self._load_archive)
        return True

    def _finish_load(
        self,
        *,
        demo: bool,
        initial: bool = True,
        notify: bool = True,
    ) -> None:
        self.demo = demo
        self._vault_ready = True
        self._trash_loaded = False
        self.trash_items = []
        self._trash_raw_items = []
        if demo:
            self._archive_loaded = True
        if self._archive_loaded:
            self.archive_items = parse_items(self._archive_raw_items, self.folders)
        else:
            self.archive_items = []
        self._by_id = {item.id: item for item in self.items}
        for item in self.items:
            self._by_id.setdefault(item.id, item)
        for item in self.archive_items:
            self._by_id.setdefault(item.id, item)
        for item in self.trash_items:
            self._by_id.setdefault(item.id, item)
        self._raw_by_id = {
            str(raw.get("id", "")): raw
            for raw in self._raw_items
            if isinstance(raw, dict)
        }
        for raw in self._archive_raw_items:
            if isinstance(raw, dict) and raw.get("id"):
                self._raw_by_id.setdefault(str(raw["id"]), raw)
        self.health = analyze(self.items)
        self._health_ids = self.health.id_map()
        self._search_index = None
        self._search_index_key = None
        self._ensure_columns()

        sidebar = self.query_one("#sidebar", Sidebar)
        previous = self.filter
        sidebar.set_filters(self._build_filters())
        sidebar.update_counts(self._counts())

        # keep the user's filter when it still exists, otherwise fall back
        if any(f.id == previous.id for f in sidebar.filters):
            self.filter = previous
            sidebar.select_filter(previous.id)
        else:
            self.filter = Filter("all", "all", "All items", color=c("#7aa2f7"))

        if initial:
            self._selected_id = None
            self._pending_sync = None
        self._update_header()
        self._apply()
        if self.filter.kind == "trash":
            self._load_trash()
        if initial:
            self.query_one("#items", DataTable).focus()
            if not demo and notify:
                self.notify(
                    f"{len(self.items)} items loaded"
                    + (f" · last sync {self.last_sync[:10]}" if self.last_sync else "")
                )
            if not demo:
                # initial load is followed by an immediate server sync
                self.call_later(self.request_sync, "startup")

    def _fatal(self, title: str, detail: str, can_retry: bool = True) -> None:
        # If the optimistic unlock prompt is still up, remove it silently
        # before showing the real error screen.
        if isinstance(self.screen, UnlockScreen):
            self._suppress_unlock_exit = True
            self._early_unlock_active = False
            try:
                self.screen.dismiss(None)
            except Exception:
                self._suppress_unlock_exit = False

        def handler(result: str | None) -> None:
            self._flush_pending_sync()
            if result == "demo":
                self.demo = True
                self._suppress_unlock_exit = False
                self._load_vault()
            elif result == "retry":
                self._suppress_unlock_exit = False
                self._load_vault()
            else:
                self._exiting = True
                self.exit(1)

        self.push_screen(ErrorScreen(title, detail, can_retry=can_retry), handler)

    def _network_fatal(self, exc: BaseException) -> None:
        """Show a readable error for "bw could not reach the server"."""
        lines = [line for line in str(exc).splitlines() if line.strip()]
        first = (lines[0] if lines else "connection failed").strip()
        if len(first) > 140:  # cut on a word boundary instead of mid-token
            first = first[:140].rsplit(" ", 1)[0] + " …"
        hints = [
            "bw can only read a vault while it can reach the Bitwarden server.",
            "check your internet connection / VPN / proxy, then press Retry "
            "(or press d for the demo vault).",
        ]
        if getattr(self.client, "forced_ipv4", False):
            hints.append(
                "beaw already asks bw for IPv4 because IPv6 to the server is "
                "unreachable on this machine."
            )
        else:
            hints.append("if IPv6 is broken here, retry with BEAW_DNS=ipv4first.")
        self._fatal(
            "Cannot reach the Bitwarden server",
            f"{first}\n\n" + "\n".join(hints),
            can_retry=True,
        )

    @staticmethod
    def _short_error(exc: BaseException) -> str:
        first = (str(exc).splitlines() or ["error"])[0].strip()
        if is_network_error(first):
            return "no connection to the Bitwarden server - check your network"
        return first[:120]

    def _ask_unlock(self, email: str, hint: str = "") -> None:
        if self._exiting:
            return
        if email:
            self.email = email
        current = self.screen
        if isinstance(current, UnlockScreen):
            # Already prompting.  An optimistic startup prompt that has not
            # been confirmed by the status probe yet must be replaced when the
            # real answer differs (for example "not logged in" or "vault is
            # locked"), otherwise the user would type a master password for a
            # problem the password cannot fix.
            if self._early_unlock_active:
                self._suppress_unlock_exit = True
                self._early_unlock_active = False
                try:
                    current.dismiss(None)
                except Exception:  # noqa: BLE001 - fall through to fresh prompt
                    self._suppress_unlock_exit = False
                self._push_unlock(self.email, hint)
                return
            # already prompting; just refresh the explanatory hint
            if hint:
                try:
                    current.query_one("#unlock-hint", Static).update(hint)
                except Exception:
                    pass
            return
        self._push_unlock(self.email, hint)

    # ------------------------------------------------------------- filtering
    def _build_filters(self) -> list[Filter]:
        filters = [
            Filter("all", "all", "All items", color=c("#7aa2f7")),
            Filter("favorites", "favorites", f"{G.star} Favorites", color=c("#e0af68")),
            Filter.divider("TYPES"),
            Filter("type:login", "type", "Logins", value="login", color=c("#7aa2f7")),
            Filter(
                "type:note", "type", "Secure notes", value="secure note", color=c("#e0af68")
            ),
            Filter("type:card", "type", "Cards", value="card", color=c("#bb9af7")),
            Filter(
                "type:identity", "type", "Identities", value="identity", color=c("#7dcfff")
            ),
            Filter.divider("FOLDERS"),
        ]
        for folder in sorted(self.folders, key=lambda f: f.name.casefold()):
            filters.append(
                Filter(
                    f"folder:{folder.id}",
                    "folder",
                    folder.name,
                    value=folder.id,
                    color=c("#9ece6a"),
                )
            )
        filters.append(Filter.divider("HEALTH"))
        filters.append(
            Filter(
                "health:reused",
                "health",
                "Reused passwords",
                value="reused",
                color=c("#f7768e"),
            )
        )
        filters.append(
            Filter(
                "health:weak",
                "health",
                "Weak passwords",
                value="weak",
                color=c("#e0af68"),
            )
        )
        filters.append(
            Filter(
                "health:old",
                "health",
                "Old passwords",
                value="old",
                color=c("#e0af68"),
            )
        )
        filters.append(
            Filter(
                "health:no2fa",
                "health",
                "Missing 2FA",
                value="no2fa",
                color=c("#bb9af7"),
            )
        )
        filters.append(
            Filter(
                "health:http",
                "health",
                "Insecure URLs",
                value="http",
                color=c("#7dcfff"),
            )
        )
        filters.append(Filter.divider("DANGER"))
        filters.append(
            Filter(
                "archive",
                "archive",
                f"{G.archive} Archive",
                color=c("#bb9af7"),
            )
        )
        filters.append(Filter("trash", "trash", "Trash", color=c("#f7768e")))
        return filters

    def _counts(self) -> dict[str, int]:
        counts: dict[str, int] = {
            "all": len(self.items),
            "favorites": sum(1 for i in self.items if i.favorite),
        }
        for item in self.items:
            key = f"type:{item.type.label}"
            counts[key] = counts.get(key, 0) + 1
            if item.folder_id:
                fkey = f"folder:{item.folder_id}"
                counts[fkey] = counts.get(fkey, 0) + 1
        counts["health:reused"] = self.health.reused_count
        counts["health:weak"] = len(self.health.weak)
        counts["health:old"] = len(self.health.old)
        counts["health:no2fa"] = len(self.health.missing_2fa)
        counts["health:http"] = len(self.health.insecure)
        counts["archive"] = (
            len(self.archive_items) if self._archive_loaded else -1
        )
        counts["trash"] = -1 if not self._trash_loaded else len(self.trash_items)
        return counts

    def _visible(self) -> list[Item]:
        f = self.filter
        if f.kind == "trash":
            source: Iterable[Item] = self.trash_items
        elif f.kind == "archive":
            source = self.archive_items
        else:
            source = self.items

        if f.kind == "favorites":
            matched = [i for i in source if i.favorite]
        elif f.kind == "type":
            matched = [i for i in source if i.type.label == f.value]
        elif f.kind == "folder":
            matched = [i for i in source if i.folder_id == f.value]
        elif f.kind == "health":
            matched = self.health.items_for(f.value)
        else:
            matched = list(source)

        query = parse_query(self.search_text)
        if query:
            key = (
                id(source),
                f.kind,
                f.value,
                len(matched),
                self._archive_seq if f.kind == "archive" else 0,
            )
            if self._search_index_key == key:
                native = self._search_index
            else:
                native = build_index(matched, self._health_ids)
                self._search_index = native
                self._search_index_key = key if native is not None else None
            if native is not None:
                matched = filter_items(native, matched, query)
            else:
                matched = [
                    i for i in matched if query.matches(i, self._health_ids)
                ]

        if self.sort_mode == "recent":
            matched.sort(key=lambda i: (i.revision_date or ""), reverse=True)
        elif self.sort_mode == "type":
            matched.sort(key=lambda i: (int(i.type), i.name.casefold()))
        else:
            matched.sort(key=lambda i: i.sort_key)
        return matched

    def _total(self) -> int:
        if self.filter.kind == "trash":
            return len(self.trash_items)
        if self.filter.kind == "archive":
            return len(self.archive_items)
        return len(self.items)

    def _apply(self) -> None:
        if not self._vault_ready:
            return
        visible = self._visible()
        self._visible_items = visible
        self._render(visible)
        self._update_preview(visible)
        self._render_stats(len(visible))
        self.query_one("#statusbar", StatusBar).set_status(
            len(visible),
            self._total(),
            self.filter.label,
            hint=self._selection_hint(),
        )

    def _render_stats(self, shown: int) -> None:
        stats = Text()
        stats.append(f"{shown} ", style=f"bold {c('#7aa2f7')}")
        stats.append(f"shown   {G.sep}   ", style=c("#6c7292"))
        stats.append(
            f"sort: {self.sort_mode}",
            style=click_style(
                "app.cycle_sort", bold=True, color=c("#c0caf5")
            ),
        )
        stats.append(f"   {G.sep}   ", style=c("#3b4261"))
        stats.append(
            f"health {self.health.score}",
            style=click_style(
                "app.health", bold=True, color=self.health.score_color
            ),
        )
        stats.append(f"   {G.sep}   ", style=c("#3b4261"))
        stats.append(
            "sync",
            style=click_style("app.sync", bold=True, color=c("#7aa2f7")),
        )
        self.query_one("#quickstats", Static).update(stats)

    def _selection_hint(self, visible: list[Item] | None = None) -> str:
        rows = self._visible_items if visible is None else visible
        if not rows:
            return "no matches"
        item = self._by_id.get(self._selected_id) if self._selected_id else None
        if item is None:
            item = rows[0]
        detail = item.detail or item.type.label
        return f"{item.name} — {detail}"

    # ----------------------------------------------------------------- table
    def _ensure_columns(self) -> None:
        if self._columns_ready:
            return
        table = self.query_one("#items", ItemsTable)
        table.add_columns(*[label for label, _ in COLUMNS])
        self._columns_ready = True

    def _compute_widths(self) -> list[int]:
        """Target content width for every column, based on the table size."""
        table = self.query_one("#items", ItemsTable)
        padding = 2 * table.cell_padding * len(COLUMNS)
        budget = table.size.width - padding
        if budget < 40:  # very narrow terminal, keep it simple
            return [1, 6, 18, 13, 11, 6]
        w_star, w_type = 1, 6
        w_folder = max(8, min(14, budget // 8))
        rest = budget - w_star - w_type - w_folder
        w_name = max(12, int(rest * 0.42))
        w_detail = max(10, int(rest * 0.30))
        w_sub = max(8, rest - w_name - w_detail)
        return [w_star, w_type, w_name, w_detail, w_sub, w_folder]

    @staticmethod
    def _fit(text: Text, width: int) -> Text:
        """Truncate (with an ellipsis) or pad a cell so columns line up."""
        text.truncate(max(0, width), overflow="ellipsis", pad=True)
        return text

    def _cells(self, item: Item) -> list[Text]:
        widths_key = tuple(self._widths)
        cached = self._row_cache.get(item.id)
        if cached is not None and cached[0] == widths_key:
            return cached[1]
        widths = self._widths
        star = Text(
            G.star if item.favorite else " ",
            style=f"bold {c('#e0af68')}",
        )
        kind = Text(item.type.short, style=f"bold {item.type.color}")
        if item.is_deleted:
            name_style = f"bold {c('#f7768e')}"
        elif item.is_archived:
            name_style = f"bold {c('#bb9af7')}"
        else:
            name_style = f"bold {c('#c0caf5')}"
        name = Text(item.name, style=name_style)
        if item.is_archived:
            name.append(f" {G.archive}", style=c("#bb9af7"))
        if item.reprompt:
            name.append(f" {G.lock}", style=c("#e0af68"))
        detail = Text(
            item.detail or "—",
            style=c("#9ece6a") if item.detail else c("#565f89"),
        )
        sub = Text(item.sub_detail or "—", style=c("#6c7292"))
        folder = Text(
            item.folder or "—",
            style=c("#7dcfff") if item.folder else c("#3b4261"),
        )
        cells = [
            self._fit(star, widths[0]),
            self._fit(kind, widths[1]),
            self._fit(name, widths[2]),
            self._fit(detail, widths[3]),
            self._fit(sub, widths[4]),
            self._fit(folder, widths[5]),
        ]
        self._row_cache[item.id] = (widths_key, cells)
        return cells

    def reflow(self) -> None:
        """Recompute column widths after the terminal was resized."""
        if not self._vault_ready:
            return
        if self._compute_widths() != self._widths:
            self._apply()

    def _can_patch(self, new_ids: list[str]) -> bool:
        """True when the table can be updated without a full rebuild."""
        old_ids = self._rendered_ids
        if old_ids == new_ids:
            return True
        if not old_ids:
            return True
        if len(new_ids) > len(old_ids) and new_ids[: len(old_ids)] == old_ids:
            return True
        if len(new_ids) < len(old_ids):
            new_set = set(new_ids)
            if [i for i in old_ids if i in new_set] == new_ids:
                removed = len(old_ids) - len(new_ids)
                # removing rows is O(n) each in DataTable; only patch small cuts
                if removed <= max(4, len(old_ids) // 5):
                    return True
        return False

    def _patch_table(self, table: DataTable, visible: list[Item]) -> None:
        old_ids = self._rendered_ids
        new_ids = [item.id for item in visible]
        if new_ids == old_ids:
            return
        if len(new_ids) > len(old_ids) and new_ids[: len(old_ids)] == old_ids:
            # appended rows (e.g. growing a previously empty/partial view)
            for item in visible[len(old_ids):]:
                table.add_row(*self._cells(item), key=item.id)
        else:
            # pure removal that preserves order (e.g. typing narrows search)
            new_set = set(new_ids)
            for row_id in old_ids:
                if row_id not in new_set:
                    try:
                        table.remove_row(row_id)
                    except Exception:
                        pass
        self._rendered_ids = new_ids

    def _render(self, visible: list[Item]) -> None:
        table = self.query_one("#items", ItemsTable)
        widths = self._compute_widths()
        widths_changed = widths != self._widths
        self._widths = widths
        new_ids = [item.id for item in visible]

        if self._force_rebuild or widths_changed or not self._can_patch(new_ids):
            if widths_changed and not self._force_rebuild:
                self._row_cache.clear()
            table.clear()
            for item in visible:
                table.add_row(*self._cells(item), key=item.id)
            self._rendered_ids = new_ids
            self._force_rebuild = False
        elif new_ids != self._rendered_ids:
            self._patch_table(table, visible)

        if not visible:
            self._selected_id = None
            return

        target = 0
        if self._selected_id is not None:
            try:
                target = new_ids.index(self._selected_id)
            except ValueError:
                self._selected_id = new_ids[0]
                target = 0
        else:
            self._selected_id = new_ids[0]
        if (
            table.cursor_coordinate.row != target
            or table.cursor_coordinate.column != 0
        ):
            table.move_cursor(row=target, animate=False)

    # --------------------------------------------------------------- events
    @on(DataTable.RowHighlighted)
    def _row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = getattr(event.row_key, "value", None)
        if key:
            self._selected_id = key
            self._update_preview()
            # uses the cached visible rows - never re-filters the whole vault here
            self.query_one("#statusbar", StatusBar).set_status(
                len(self._visible_items),
                self._total(),
                self.filter.label,
                hint=self._selection_hint(),
            )

    @on(DataTable.RowSelected)
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        key = getattr(event.row_key, "value", None)
        if key:
            self.open_item_by_id(key)

    @on(DataTable.HeaderSelected)
    def _header_selected(self, event: DataTable.HeaderSelected) -> None:
        """Mouse support: click a column header to sort / toggle favorites."""
        if len(self.screen_stack) > 1:
            return
        index = event.column_index
        if index == 0:
            self.action_filter_favorites()
        elif index == 1:
            self._set_sort("type")
        elif index in (2, 5):
            self._set_sort("name")
        elif index in (3, 4):
            self._set_sort("recent")

    @on(OptionList.OptionHighlighted)
    def _option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        option = event.option
        if option is None or not option.id:
            return
        if option.id == self.filter.id:
            return
        for f in self.query_one("#sidebar", Sidebar).filters:
            if f.id == option.id:
                self.filter = f
                break
        if self.filter.kind == "trash" and not self._trash_loaded:
            self._load_trash()
        self._apply()

    @on(OptionList.OptionSelected)
    def _option_selected(self, event: OptionList.OptionSelected) -> None:
        """Mouse support: clicking a sidebar entry selects that filter."""
        option = event.option
        if option is None or not option.id or option.id == self.filter.id:
            return
        self.set_filter(option.id)

    @on(Input.Changed, "#search")
    def _search_changed(self, event: Input.Changed) -> None:
        self.search_text = event.value
        # debounce typing so fast keystrokes only rebuild the table once
        if self._search_timer is not None:
            self._search_timer.stop()
        self._search_timer = self.set_timer(0.08, self._search_debounced)

    def _search_debounced(self) -> None:
        self._search_timer = None
        self._apply()

    # -------------------------------------------------------------- actions
    def action_focus_search(self) -> None:
        field = self.query_one("#search", Input)
        field.focus()  # Input(select_on_focus=True) selects the current query

    def action_cycle_focus(self, direction: int = 1) -> None:
        if len(self.screen_stack) > 1:
            return
        order = [
            self.query_one("#sidebar", Sidebar),
            self.query_one("#items", DataTable),
            self.query_one("#search", Input),
        ]
        focused = self.focused
        try:
            index = order.index(focused)  # type: ignore[arg-type]
        except ValueError:
            index = -1 if direction > 0 else 0
        order[(index + direction) % len(order)].focus()

    def _cancel_search_timer(self) -> None:
        if self._search_timer is not None:
            self._search_timer.stop()
            self._search_timer = None

    def action_escape(self) -> None:
        if len(self.screen_stack) > 1:
            return
        field = self.query_one("#search", Input)
        if self.focused is field:
            if field.value:
                field.value = ""
                self.search_text = ""
                self._cancel_search_timer()
                self._apply()
            self.query_one("#items", ItemsTable).focus()
            return
        if self.search_text or self.filter.id != "all":
            self.search_text = ""
            field.value = ""
            self._cancel_search_timer()
            self.set_filter("all")
            self.query_one("#items", DataTable).focus()

    def set_filter(self, filter_id: str) -> None:
        sidebar = self.query_one("#sidebar", Sidebar)
        for f in sidebar.filters:
            if f.id == filter_id:
                self.filter = f
                break
        else:
            return
        sidebar.select_filter(filter_id)
        if self.filter.kind == "trash" and not self._trash_loaded:
            self._load_trash()
        if (
            self.filter.kind == "archive"
            and not self.demo
            and self.session
            and self.client is not None
        ):
            if not self._archive_loaded:
                self._load_archive()
            elif not self._archive_available:
                self.notify(
                    "archive requires Bitwarden Premium and the archive "
                    "feature flag",
                    severity="warning",
                )
        self._apply()

    def action_quick_filter(self, filter_id: str) -> None:
        if len(self.screen_stack) > 1:
            return
        self.set_filter(filter_id)

    def action_filter_favorites(self) -> None:
        if len(self.screen_stack) > 1:
            return
        if self.filter.kind == "favorites":
            self.set_filter("all")
        else:
            self.set_filter("favorites")

    def _set_sort(self, mode: str) -> None:
        if mode not in SORTS:
            return
        changed = mode != self.sort_mode
        self.sort_mode = mode
        self.notify(f"sorted by {self.sort_mode}")
        if changed:
            self._apply()

    def action_cycle_sort(self) -> None:
        if len(self.screen_stack) > 1:
            return
        self._set_sort(SORTS[(SORTS.index(self.sort_mode) + 1) % len(SORTS)])

    def action_reload(self) -> None:
        if len(self.screen_stack) > 1:
            return
        self._set_busy(True)
        self._reload()

    def action_sync(self) -> None:
        if len(self.screen_stack) > 1:
            return
        self.request_sync("manual")

    def action_health(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return
        if not self.health.items:
            self.notify("no logins to check")
            return

        def handler(result: str | None) -> None:
            if result:
                if any(f.id == result for f in self.query_one("#sidebar", Sidebar).filters):
                    self.set_filter(result)
                else:
                    self.set_filter("all")
            self._flush_pending_sync()

        self.push_screen(HealthScreen(self.health), handler)

    def action_open_item(self) -> None:
        if len(self.screen_stack) > 1:
            return
        if self._selected_id:
            self.open_item_by_id(self._selected_id)

    def open_item_by_id(self, item_id: str) -> None:
        item = self._by_id.get(item_id)
        if item is None:
            return
        self.push_screen(ItemScreen(item), self._on_item_closed)

    def _on_item_closed(self, _result: Any = None) -> None:
        self._flush_pending_sync()

    def _selected_item(self) -> Item | None:
        if not self._selected_id:
            return None
        return self._by_id.get(self._selected_id)

    def _copy_selected(self, getter, label: str) -> None:
        if len(self.screen_stack) > 1:
            return
        item = self._selected_item()
        if item is None:
            self.notify("nothing selected", severity="warning")
            return
        value = getter(item)
        if not value:
            self.notify(f"{label} is empty for {item.name}", severity="warning")
            return
        self.copy_with_clear(value, label)

    def action_copy_username(self) -> None:
        self._copy_selected(lambda i: i.username, "username")

    def action_copy_password(self) -> None:
        self._copy_selected(lambda i: i.password, "password")

    def action_copy_totp(self) -> None:
        from .totp import totp as _totp

        self._copy_selected(lambda i: _totp(i.totp) or "", "2fa code")

    # ------------------------------------------------------------- preview
    def _preview_enabled(self) -> bool:
        if self._preview_forced is not None:
            return self._preview_forced
        if self.preview_mode == "on":
            return True
        if self.preview_mode == "off":
            return False
        return (self.size.width or 0) >= PREVIEW_AUTO_WIDTH

    def _update_preview_visibility(self) -> None:
        enabled = self._preview_enabled()
        self._preview_visible = enabled
        try:
            preview = self.query_one("#preview", PreviewPane)
        except Exception:
            return
        preview.set_class(not enabled, "hidden")
        if enabled:
            self._update_preview()

    def _update_preview(self, visible: list[Item] | None = None) -> None:
        if not getattr(self, "_preview_visible", False):
            return
        try:
            preview = self.query_one("#preview", PreviewPane)
        except Exception:
            return
        rows = self._visible_items if visible is None else visible
        item = self._by_id.get(self._selected_id) if self._selected_id else None
        if item is None:
            item = rows[0] if rows else None
        preview.set_item(item)

    def action_toggle_preview(self) -> None:
        if len(self.screen_stack) > 1:
            return
        current = self._preview_enabled()
        self._preview_forced = not current
        self._update_preview_visibility()
        self.notify("preview on" if self._preview_forced else "preview off")

    # ----------------------------------------------------------- clipboard
    def copy_with_clear(self, value: str, label: str = "value") -> None:
        """Copy *value* and schedule the clipboard to be cleared after a delay."""
        if not value:
            self.notify(f"nothing to copy for {label}", severity="warning")
            return
        copy_text(self, value)
        self._clipboard_token += 1
        token = self._clipboard_token
        if self._clipboard_timer is not None:
            self._clipboard_timer.stop()
            self._clipboard_timer = None
        seconds = self.clipboard_clear_seconds
        if seconds and seconds > 0:
            self._clipboard_timer = self.set_timer(
                seconds, lambda: self._clear_clipboard(token)
            )
            self.notify(f"{label} copied to clipboard - clears in {int(round(seconds))}s")
        else:
            self.notify(f"{label} copied to clipboard")

    def _clear_clipboard(self, token: int) -> None:
        if token != self._clipboard_token:
            return
        self._clipboard_timer = None
        self._clipboard_token += 1
        clear_text(self)
        self.notify("clipboard cleared")

    # ---------------------------------------------------------- auto lock
    def _check_auto_lock(self) -> None:
        if self.demo or not self._vault_ready:
            return
        if len(self.screen_stack) > 1:
            self._last_activity = time.monotonic()
            return
        if not self.session or not self.auto_lock_minutes or self.auto_lock_minutes <= 0:
            return
        if time.monotonic() - self._last_activity < self.auto_lock_minutes * 60:
            return
        self._perform_lock("inactivity")

    def action_lock(self) -> None:
        if len(self.screen_stack) > 1:
            return
        if self.demo:
            self.notify("demo vault cannot be locked", severity="warning")
            return
        if not self.session:
            self.notify("vault is already locked")
            return
        self._perform_lock("manual")

    def _perform_lock(self, reason: str = "manual") -> None:
        old_session = self.session
        self.session = ""
        self._status_known = False
        self._pending_sync = None
        self._syncing = False
        self._sync_state = "locked"
        if self._clipboard_timer is not None:
            self._clipboard_timer.stop()
            self._clipboard_timer = None
        self._clipboard_token += 1
        clear_text(self)

        # wipe vault data from memory/UI while the unlock prompt is up
        self.items = []
        self.archive_items = []
        self.trash_items = []
        self.folders = []
        self._raw_items = []
        self._raw_folders = []
        self._archive_raw_items = []
        self._trash_raw_items = []
        self._raw_by_id.clear()
        self._by_id.clear()
        self._visible_items = []
        self._selected_id = None
        self._archive_loaded = False
        self._archive_available = False
        self._archive_loading = False
        self._archive_seq += 1
        self._active_fingerprint = None
        self._vault_fingerprint = None
        self._trash_loaded = False
        self.health = analyze([])
        self._health_ids = {}
        self._search_index = None
        self._search_index_key = None
        self._row_cache.clear()
        self._force_rebuild = True
        try:
            self._update_header()
            self._apply()
        except Exception:
            pass

        if old_session and not self.demo and self.client is not None:
            self._lock_remote(self.client)

        hint = (
            "Vault locked after inactivity - enter your master password to continue"
            if reason == "inactivity"
            else "Vault locked - enter your master password to unlock again"
        )

        def handler(result: str | None) -> None:
            if result:
                self.session = result
                self._status_known = False
                self._last_activity = time.monotonic()
                self._set_busy(True)
                self._load_vault()
            else:
                self.exit(0)

        self.push_screen(UnlockScreen(self.email, hint=hint), handler)

    @work(thread=True, exclusive=True, group="lock")
    def _lock_remote(self, client: Any) -> None:
        try:
            with self._vault_lock:
                client.lock()
        except Exception as exc:  # noqa: BLE001 - local wipe already happened
            try:
                self.call_from_thread(
                    self.notify,
                    f"bw lock failed: {self._short_error(exc)}",
                    severity="warning",
                )
            except Exception:
                pass

    # ----------------------------------------------------------- generator
    def action_generator(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return

        def handler(result: str | None) -> None:
            if result:
                self.copy_with_clear(result, "generated password")
            self._flush_pending_sync()

        self.push_screen(GeneratorScreen(), handler)

    # ------------------------------------------------------------ palette
    def action_palette(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return

        def handler(result: str | None) -> None:
            if result:
                self.open_item_by_id(result)
            else:
                self._flush_pending_sync()

        self.push_screen(PaletteScreen(self.items, self._health_ids), handler)

    # --------------------------------------------------------------- CRUD
    def toggle_favorite(self, item: Item) -> None:
        """Toggle *item*'s favorite flag (used by the detail view's ``f`` key)."""
        if not self._vault_ready:
            return
        if self.readonly:
            self.notify("read-only mode: cannot change favorites", severity="warning")
            return
        if item.is_deleted or item.is_archived:
            self.notify(
                "restore the item before changing its favorite flag",
                severity="warning",
            )
            return
        target = not item.favorite
        if self.demo:
            raw = next(
                (
                    entry
                    for entry in self._demo_raw_items
                    if isinstance(entry, dict) and str(entry.get("id")) == item.id
                ),
                None,
            )
            if raw is None:
                self.notify("item not found", severity="warning")
                return
            raw["favorite"] = target
            raw["revisionDate"] = self._now_iso()
            item.favorite = target
            self._apply_demo()
            self._selected_id = item.id
            self._apply()
            self.notify(
                "added to favorites" if target else "removed from favorites"
            )
            return

        base = self._raw_by_id.get(item.id)
        if base is None:
            self.notify("item not found", severity="warning")
            return
        previous = item.favorite
        item.favorite = target
        self._set_busy(True)
        self._favorite_worker(item, target, previous, deepcopy(base))

    @work(thread=True, exclusive=True, group="mutate")
    def _favorite_worker(
        self,
        item: Item,
        target: bool,
        previous: bool,
        base_raw: dict[str, Any],
    ) -> None:
        client = self.client
        session = self.session
        if client is None or not session:
            self.call_from_thread(
                self._favorite_failed, item, previous, "vault is not unlocked"
            )
            return
        try:
            with self._vault_lock:
                base = base_raw
                getter = getattr(client, "get_item", None)
                if callable(getter):
                    try:
                        base = getter(item.id, session)
                    except BwError:
                        pass
                raw = deepcopy(base) if isinstance(base, dict) else {}
                raw["favorite"] = target
                saved = client.save_item(raw, session, item_id=item.id)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(
                self._favorite_failed, item, previous, self._short_error(exc)
            )
            return
        saved_id = (
            str(saved.get("id"))
            if isinstance(saved, dict) and saved.get("id")
            else item.id
        )
        self.call_from_thread(
            self._mutation_done,
            "added to favorites" if target else "removed from favorites",
            saved_id,
        )

    def _favorite_failed(self, item: Item, previous: bool, message: str) -> None:
        item.favorite = previous
        self._mutation_failed(message, "could not update favorite")

    def _can_write(self, what: str = "modify items") -> bool:
        if not self._vault_ready:
            return False
        if self.readonly:
            self.notify(f"read-only mode: cannot {what}", severity="warning")
            return False
        return True

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    @staticmethod
    def _raw_from_payload(
        payload: dict[str, Any],
        base: dict[str, Any] | None = None,
        *,
        now: str = "",
        item_id: str | None = None,
        demo: bool = False,
    ) -> dict[str, Any]:
        raw = deepcopy(base) if isinstance(base, dict) else {}
        type_id = {
            "login": 1,
            "note": 2,
            "card": 3,
            "identity": 4,
        }.get(str(payload.get("type") or "login"), 1)
        raw["type"] = type_id
        raw["name"] = payload.get("name") or "Untitled"
        raw["favorite"] = bool(payload.get("favorite", False))
        raw["folderId"] = payload.get("folder_id") or None
        notes = payload.get("notes") or ""
        raw["notes"] = notes if notes else None
        raw["reprompt"] = 1 if payload.get("reprompt") else 0
        raw.setdefault("fields", [])
        raw.setdefault("collectionIds", [])

        if type_id == 1:
            login = raw.get("login")
            if not isinstance(login, dict):
                login = {}
            url = (payload.get("url") or "").strip()
            existing_uris = login.get("uris")
            if not isinstance(existing_uris, list):
                existing_uris = []
            if url:
                # The edit form only shows the primary URL.  Keep any
                # additional URLs (and the primary match rule when it did not
                # change) instead of silently dropping them on every edit.
                old_primary = (
                    existing_uris[0]
                    if existing_uris and isinstance(existing_uris[0], dict)
                    else {}
                )
                match = (
                    old_primary.get("match")
                    if str(old_primary.get("uri") or "") == url
                    else None
                )
                uris: list[dict[str, Any]] = [{"uri": url, "match": match}]
                for entry in existing_uris[1:]:
                    if isinstance(entry, dict) and entry.get("uri"):
                        uris.append(dict(entry))
                login["uris"] = uris
            else:
                login["uris"] = []
            login["username"] = payload.get("username") or ""
            new_password = payload.get("password") or ""
            old_password = str(login.get("password") or "")
            if item_id and old_password and old_password != new_password:
                raw_history = raw.get("passwordHistory")
                if not isinstance(raw_history, list):
                    raw_history = []
                history = [
                    entry
                    for entry in raw_history
                    if isinstance(entry, dict)
                ]
                if not history or str(history[0].get("password") or "") != old_password:
                    history.insert(
                        0,
                        {
                            "lastUsedDate": str(
                                now
                                or datetime.now(timezone.utc).isoformat()
                            ),
                            "password": old_password,
                        },
                    )
                raw["passwordHistory"] = history[:10]
            login["password"] = new_password
            login["totp"] = payload.get("totp") or None
            raw["login"] = login
        else:
            raw.pop("login", None)
            if type_id == 2:
                if not isinstance(raw.get("secureNote"), dict):
                    raw["secureNote"] = {"type": 0}
            elif type_id == 3:
                if not isinstance(raw.get("card"), dict):
                    raw["card"] = {
                        "cardholderName": None,
                        "brand": None,
                        "number": None,
                        "expMonth": None,
                        "expYear": None,
                        "code": None,
                    }
            elif type_id == 4:
                if not isinstance(raw.get("identity"), dict):
                    raw["identity"] = {
                        "title": "",
                        "firstName": "",
                        "middleName": "",
                        "lastName": "",
                        "company": "",
                        "email": "",
                        "phone": "",
                        "username": "",
                        "address1": "",
                        "address2": "",
                        "city": "",
                        "postalCode": "",
                        "country": "",
                        "ssn": "",
                        "passportNumber": "",
                        "licenseNumber": "",
                    }

        if demo or item_id:
            if item_id:
                raw["id"] = item_id
            if now:
                raw["revisionDate"] = now
            if now:
                raw.setdefault("creationDate", now)
        return raw

    def action_add_item(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return
        if not self._can_write("add items"):
            return

        def handler(payload: dict[str, Any] | None) -> None:
            if payload:
                self._save_payload(payload, None)
            self._flush_pending_sync()

        self.push_screen(
            ItemEditScreen(None, self.folders, readonly=self.readonly), handler
        )

    def action_edit_item(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return
        if not self._can_write("edit items"):
            return
        item = self._selected_item()
        if item is None:
            self.notify("nothing selected", severity="warning")
            return
        if item.is_deleted or self.filter.kind == "trash":
            self.notify("restore the item before editing it", severity="warning")
            return
        if item.is_archived:
            self.notify("unarchive the item before editing it", severity="warning")
            return

        def handler(payload: dict[str, Any] | None) -> None:
            if payload:
                self._save_payload(payload, item.id)
            self._flush_pending_sync()

        self.push_screen(
            ItemEditScreen(item, self.folders, readonly=self.readonly), handler
        )

    def _save_payload(self, payload: dict[str, Any], editing_id: str | None) -> None:
        if self.demo:
            now = self._now_iso()
            if editing_id:
                base = self._raw_by_id.get(editing_id)
                if base is None:
                    base = next(
                        (
                            r
                            for r in self._demo_raw_items
                            if str(r.get("id")) == editing_id
                        ),
                        None,
                    )
                raw = self._raw_from_payload(
                    payload, base, now=now, item_id=editing_id, demo=True
                )
                for index, existing in enumerate(self._demo_raw_items):
                    if str(existing.get("id")) == editing_id:
                        self._demo_raw_items[index] = raw
                        break
                else:
                    self._demo_raw_items.append(raw)
                message = "item saved"
            else:
                self._demo_counter += 1
                new_id = f"demo-new-{self._demo_counter}"
                raw = self._raw_from_payload(
                    payload, None, now=now, item_id=new_id, demo=True
                )
                raw["id"] = new_id
                raw["creationDate"] = now
                self._demo_raw_items.append(raw)
                editing_id = new_id
                message = "item created"
            self._apply_demo()
            self._selected_id = editing_id
            self._apply()
            self.notify(message)
            return

        self._set_busy(True)
        base = self._raw_by_id.get(editing_id) if editing_id else None
        self._save_item_worker(payload, editing_id, deepcopy(base) if base else None)

    @work(thread=True, exclusive=True, group="mutate")
    def _save_item_worker(
        self,
        payload: dict[str, Any],
        editing_id: str | None,
        base_raw: dict[str, Any] | None,
    ) -> None:
        client = self.client
        session = self.session
        if client is None or not session:
            self.call_from_thread(self._mutation_failed, "vault is not unlocked")
            return
        try:
            with self._vault_lock:
                base = base_raw
                if editing_id:
                    getter = getattr(client, "get_item", None)
                    if callable(getter):
                        try:
                            base = getter(editing_id, session)
                        except BwError:
                            pass
                raw = self._raw_from_payload(
                    payload, base, item_id=editing_id, demo=False, now=""
                )
                if not editing_id:
                    raw.pop("id", None)
                    raw.pop("creationDate", None)
                    raw.pop("revisionDate", None)
                saved = client.save_item(raw, session, item_id=editing_id)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self._mutation_failed, self._short_error(exc))
            return
        saved_id = (
            str(saved.get("id"))
            if isinstance(saved, dict) and saved.get("id")
            else editing_id
        )
        self.call_from_thread(
            self._mutation_done, "item saved" if editing_id else "item created", saved_id
        )

    def _mutation_done(self, message: str, saved_id: str | None) -> None:
        if saved_id:
            self._selected_id = saved_id
        self.notify(message)
        self._set_busy(True)
        self._reload()

    def _mutation_failed(self, message: str, prefix: str = "could not save") -> None:
        self._set_busy(False)
        self.notify(f"{prefix}: {message}", severity="error")

    def action_delete_item(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return
        if not self._can_write("delete items"):
            return
        item = self._selected_item()
        if item is None:
            self.notify("nothing selected", severity="warning")
            return
        permanent = bool(item.is_deleted or self.filter.kind == "trash")
        if permanent:
            title = "Permanently delete?"
            body = (
                f'Permanently delete "{item.name}"? This cannot be undone.'
            )
            label = "Delete forever"
        else:
            title = "Move to trash?"
            body = (
                f'Move "{item.name}" to the trash? '
                "You can restore it later from Trash."
            )
            label = "Move to trash"

        def handler(confirmed: bool | None) -> None:
            if confirmed:
                self._delete_id(item.id, permanent)
            self._flush_pending_sync()

        self.push_screen(
            ConfirmScreen(title, body, confirm_label=label), handler
        )

    def _delete_id(self, item_id: str, permanent: bool) -> None:
        if self.demo:
            now = self._now_iso()
            if permanent:
                self._demo_trash_raw = [
                    r for r in self._demo_trash_raw if str(r.get("id")) != item_id
                ]
                message = "item permanently deleted"
            else:
                found = None
                for store in (self._demo_raw_items, self._demo_archive_raw):
                    remaining = []
                    for raw in store:
                        if str(raw.get("id")) == item_id:
                            found = deepcopy(raw)
                        else:
                            remaining.append(raw)
                    store[:] = remaining
                    if found is not None:
                        break
                if found is None:
                    self.notify("item not found", severity="warning")
                    return
                found["deletedDate"] = now
                found["revisionDate"] = now
                self._demo_trash_raw.append(found)
                message = "moved to trash"
            self._apply_demo()
            self.notify(message)
            return
        self._set_busy(True)
        self._delete_worker(item_id, permanent)

    @work(thread=True, exclusive=True, group="mutate")
    def _delete_worker(self, item_id: str, permanent: bool) -> None:
        client = self.client
        session = self.session
        if client is None or not session:
            self.call_from_thread(self._mutation_failed, "vault is not unlocked")
            return
        try:
            with self._vault_lock:
                client.delete_item(item_id, session, permanent=permanent)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self._mutation_failed, self._short_error(exc))
            return
        self.call_from_thread(
            self._mutation_done,
            "item permanently deleted" if permanent else "moved to trash",
            None,
        )

    # -------------------------------------------------------------- archive
    def action_archive_item(self) -> None:
        """Archive the selected item, or unarchive it in the Archive view."""
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return
        if not self._can_write("archive items"):
            return
        item = self._selected_item()
        if item is None:
            self.notify("nothing selected", severity="warning")
            return
        if item.is_deleted or self.filter.kind == "trash":
            self.notify(
                "restore the item from trash before archiving it",
                severity="warning",
            )
            return
        if item.is_archived:
            self._unarchive_item(item, require_available=True)
            return
        if not self.demo and self._archive_loaded and not self._archive_available:
            self.notify(
                "archive is not available - Bitwarden Premium and the archive "
                "feature flag are required",
                severity="warning",
            )
            return
        if self.demo:
            now = self._now_iso()
            found = None
            remaining = []
            for raw in self._demo_raw_items:
                if str(raw.get("id")) == item.id:
                    found = deepcopy(raw)
                else:
                    remaining.append(raw)
            if found is None:
                self.notify("item not found", severity="warning")
                return
            self._demo_raw_items[:] = remaining
            found["archivedDate"] = now
            found["revisionDate"] = now
            self._demo_archive_raw.append(found)
            self._apply_demo()
            self.notify("item archived")
            return
        self._set_busy(True)
        self._archive_worker(item.id)

    def _unarchive_item(self, item: Item, *, require_available: bool = False) -> None:
        if (
            require_available
            and not self.demo
            and self._archive_loaded
            and not self._archive_available
        ):
            self.notify(
                "archive is not available - Bitwarden Premium and the archive "
                "feature flag are required",
                severity="warning",
            )
            return
        if self.demo:
            now = self._now_iso()
            found = None
            remaining = []
            for raw in self._demo_archive_raw:
                if str(raw.get("id")) == item.id:
                    found = deepcopy(raw)
                else:
                    remaining.append(raw)
            if found is None:
                self.notify("item not found", severity="warning")
                return
            self._demo_archive_raw[:] = remaining
            found.pop("archivedDate", None)
            found["revisionDate"] = now
            self._demo_raw_items.append(found)
            self._apply_demo()
            self.notify("item unarchived")
            return
        self._set_busy(True)
        self._archive_worker(item.id, archive=False)

    @work(thread=True, exclusive=True, group="mutate")
    def _archive_worker(self, item_id: str, archive: bool = True) -> None:
        client = self.client
        session = self.session
        if client is None or not session:
            self.call_from_thread(
                self._mutation_failed, "vault is not unlocked", "archive failed"
            )
            return
        try:
            with self._vault_lock, self._archive_lock:
                if archive:
                    client.archive_item(item_id, session)
                else:
                    # bw restore item auto-detects archived ciphers; clients
                    # that expose a dedicated unarchive call can handle it too
                    unarchive = getattr(client, "unarchive_item", None)
                    if callable(unarchive):
                        unarchive(item_id, session)
                    else:
                        client.restore_item(item_id, session)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(
                self._mutation_failed, self._short_error(exc), "archive failed"
            )
            return
        self.call_from_thread(
            self._mutation_done,
            "item archived" if archive else "item unarchived",
            None,
        )

    def action_restore_item(self) -> None:
        if len(self.screen_stack) > 1 or not self._vault_ready:
            return
        if not self._can_write("restore items"):
            return
        item = self._selected_item()
        if item is None or (
            not item.is_deleted
            and not item.is_archived
            and self.filter.kind not in ("trash", "archive")
        ):
            self.notify(
                "select an item in Trash or Archive to restore", severity="warning"
            )
            return
        if item.is_archived and not item.is_deleted:
            # Restoring from the Archive view should still be attempted even
            # when archive support looked unavailable, so an unexpected server
            # error is surfaced instead of silently blocking the restore.
            self._unarchive_item(item, require_available=False)
            return
        if self.demo:
            found = None
            remaining = []
            for raw in self._demo_trash_raw:
                if str(raw.get("id")) == item.id:
                    found = deepcopy(raw)
                else:
                    remaining.append(raw)
            if found is None:
                self.notify("item not found", severity="warning")
                return
            self._demo_trash_raw = remaining
            found.pop("deletedDate", None)
            found["revisionDate"] = self._now_iso()
            if found.get("archivedDate"):
                self._demo_archive_raw.append(found)
            else:
                self._demo_raw_items.append(found)
            self._apply_demo()
            self.notify("item restored")
            return
        self._set_busy(True)
        self._restore_worker(item.id)

    @work(thread=True, exclusive=True, group="mutate")
    def _restore_worker(self, item_id: str) -> None:
        client = self.client
        session = self.session
        if client is None or not session:
            self.call_from_thread(self._mutation_failed, "vault is not unlocked")
            return
        try:
            with self._vault_lock:
                client.restore_item(item_id, session)
        except Exception as exc:  # noqa: BLE001
            self.call_from_thread(self._mutation_failed, self._short_error(exc))
            return
        self.call_from_thread(self._mutation_done, "item restored", None)
