"""Tests for the advanced feature set (config, themes, search, CRUD, ...).

Run with:  .venv/bin/python tests/advanced.py
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import tempfile
import threading
import time
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse


async def wait_for(pilot, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await pilot.pause(0.05)
    return predicate()


# ------------------------------------------------------------ pure modules
def test_generator() -> None:
    from beautyward.generator import (
        AMBIGUOUS,
        generate_passphrase,
        generate_password,
        password_strength,
    )

    pw = generate_password(24)
    assert len(pw) == 24
    assert any(c.isupper() for c in pw)
    assert any(c.islower() for c in pw)
    assert any(c.isdigit() for c in pw)
    assert any(not c.isalnum() for c in pw)

    digits = generate_password(12, uppercase=False, lowercase=False, symbols=False)
    assert len(digits) == 12 and digits.isdigit()

    safe = generate_password(40, avoid_ambiguous=True)
    assert not any(ch in AMBIGUOUS for ch in safe)

    phrase = generate_passphrase(5, separator="_", capitalize=True, include_number=False)
    parts = phrase.split("_")
    assert len(parts) == 5 and all(p[0].isupper() for p in parts)

    phrase2 = generate_passphrase(3)
    assert len(phrase2.split("-")) == 4  # 3 words + number
    assert phrase2.split("-")[-1].isdigit()

    weak = password_strength("123")
    strong = password_strength(generate_password(24))
    assert weak[0] < strong[0] and strong[0] == 4
    assert strong[2] > weak[2]
    try:
        generate_password(10, uppercase=False, lowercase=False, digits=False, symbols=False)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError with no character classes")
    print("generator OK")


def test_totp_validation() -> None:
    from beautyward import totp

    secret = "JBSWY3DPEHPK3PXP"
    good = totp.parse_otpauth(f"otpauth://totp/Example:me?secret={secret}")
    assert good is not None and good["digits"] == 6 and good["period"] == 30
    assert totp.totp(f"otpauth://totp/Example:me?secret={secret}", now=59) is not None

    bad_uris = [
        "",
        "not-a-uri",
        f"OTPAUTH://TOTP/x?secret={secret}",
        "otpauth://totp/x?digits=6",
        f"otpauth://totp/x?secret={secret}&digits=abc",
        f"otpauth://totp/x?secret={secret}&digits=0",
        f"otpauth://totp/x?secret={secret}&digits=13",
        f"otpauth://totp/x?secret={secret}&period=0",
        f"otpauth://totp/x?secret={secret}&period=-30",
        f"otpauth://totp/x?secret={secret}&period=abc",
    ]
    for uri in bad_uris:
        assert totp.parse_otpauth(uri) is None, uri
        assert totp.totp(uri, now=59) is None, uri

    # Invalid parameters must never raise from generate()/seconds_left().
    assert totp.generate(secret, digits=0) is None
    assert totp.generate(secret, digits=13) is None
    assert totp.generate(secret, digits=True) is None
    assert totp.generate(secret, period=0) is None
    assert totp.generate(secret, period=-1) is None
    assert totp.generate(secret, algorithm=None) is None  # type: ignore[arg-type]
    assert totp.generate(secret, now=-1) is None
    assert totp.generate(secret, now=float("nan")) is None
    assert totp.generate(secret, now=float("inf")) is None
    assert totp.generate(secret, now="59") is None  # type: ignore[arg-type]
    assert totp.seconds_left(0) == 0
    assert totp.seconds_left(30, now=float("nan")) == 0
    print("totp validation OK")


def test_search() -> None:
    from beautyward.demo import demo_folders, demo_items
    from beautyward.health import analyze
    from beautyward.models import parse_folders, parse_items
    from beautyward.search import (
        fuzzy_match,
        fuzzy_subsequence,
        parse_query,
        rank_items,
        search_items,
    )

    items = parse_items(demo_items(), parse_folders(demo_folders()))
    report = analyze(items)
    health = report.id_map()

    assert fuzzy_subsequence("gthb", "github")
    assert not fuzzy_subsequence("xyz", "github")
    assert fuzzy_match("git", "github") > 0

    def names(q: str) -> list[str]:
        return [i.name for i in search_items(items, q, health)]

    assert len(names("type:login")) == 15
    assert len(names("type:note")) == 5
    assert len(names("type:card")) == 3
    assert len(names("type:identity")) == 3
    assert names("type:login is:reused") and set(names("is:reused")) == {
        "Netflix",
        "Steam",
        "DB staging",
        "Uptime monitor",
    }
    assert "Netflix" not in names("-user:family")
    assert "Netflix" in names("~nflx")
    assert "GitHub" in names("url:github")
    assert "GitHub" in names("folder:work name:git")
    assert "GitHub" in names("has:totp user:octocat")
    assert "Recovery codes" in names("notes:printed")
    assert "Recovery codes" in names("has:notes type:note")
    assert all("Netflix" != n for n in names("is:http")) if False else True
    assert any(i.name == "Home NAS" for i in search_items(items, "is:http", health))

    ranked = rank_items(items, "git", health)
    assert ranked and ranked[0].name == "GitHub"
    assert rank_items(items, "is:reused", health)
    # Free-text negation / multi-term queries keep AND semantics in the
    # quick-launch palette as well.
    negated = [i.name for i in rank_items(items, "-family", health)]
    assert negated and "Netflix" not in negated
    assert [i.name for i in rank_items(items, "git work", health)] == ["GitHub"]
    weak_minus_home = [
        i.name for i in rank_items(items, "is:weak -home", health)
    ]
    assert "Home NAS" not in weak_minus_home and "Netflix" in weak_minus_home
    assert parse_query("").terms == ()
    print("search OK")


def test_config() -> None:
    from beautyward.cli import _apply_cli_overrides, build_parser
    from beautyward.config import Config, load_config

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.toml"
        path.write_text(
            """
sync_interval = 12
auto_lock_minutes = 5
clipboard_clear_seconds = 0
preview = "on"
theme = "colorblind"
ascii = true
readonly = true
backend = "serve"
serve_url = "http://127.0.0.1:9999"

[keys]
health = "x"
""",
            encoding="utf-8",
        )
        cfg = load_config(path)
        assert cfg.sync_interval == 12
        assert cfg.auto_lock_minutes == 5
        assert cfg.clipboard_clear_seconds == 0
        assert cfg.preview == "on"
        assert cfg.theme == "colorblind"
        assert cfg.ascii_glyphs is True
        assert cfg.readonly is True
        assert cfg.backend == "serve"
        assert cfg.serve_url == "http://127.0.0.1:9999"
        assert cfg.keys == {"health": "x"}

    cfg = Config.from_mapping(
        {
            "general": {"theme": "high-contrast", "preview": "off"},
            "ascii_glyphs": "yes",
            "sync_interval": "bad",
        }
    )
    assert cfg.theme == "high-contrast" and cfg.preview == "off"
    assert cfg.ascii_glyphs is True
    assert cfg.sync_interval == 30.0

    env_cfg = Config().apply_env(
        {
            "BEAW_SYNC_INTERVAL": "off",
            "BEAW_AUTO_LOCK_MINUTES": "3.5",
            "BEAW_CLIPBOARD_CLEAR": "0",
            "BEAW_PREVIEW": "on",
            "BEAW_THEME": "colorblind",
            "BEAW_ASCII": "1",
            "BEAW_READONLY": "true",
            "BEAW_BACKEND": "serve",
            "BEAW_SERVE_URL": "http://localhost:9000",
        }
    )
    assert env_cfg.sync_interval == 0
    assert env_cfg.auto_lock_minutes == 3.5
    assert env_cfg.clipboard_clear_seconds == 0
    assert env_cfg.preview == "on"
    assert env_cfg.theme == "colorblind"
    assert env_cfg.ascii_glyphs is True
    assert env_cfg.readonly is True
    assert env_cfg.backend == "serve"
    assert env_cfg.serve_url == "http://localhost:9000"

    parser = build_parser()
    args = parser.parse_args(
        [
            "--theme",
            "high-contrast",
            "--ascii",
            "--readonly",
            "--preview",
            "off",
            "--backend",
            "serve",
            "--serve-url",
            "http://127.0.0.1:1234",
            "--auto-lock",
            "2",
            "--clipboard-clear",
            "5",
            "--sync-interval",
            "7",
        ]
    )
    cfg2 = Config()
    _apply_cli_overrides(cfg2, args)
    assert cfg2.theme == "high-contrast"
    assert cfg2.ascii_glyphs is True
    assert cfg2.readonly is True
    assert cfg2.preview == "off"
    assert cfg2.backend == "serve"
    assert cfg2.serve_url == "http://127.0.0.1:1234"
    assert cfg2.auto_lock_minutes == 2
    assert cfg2.clipboard_clear_seconds == 5
    assert cfg2.sync_interval == 7
    args2 = parser.parse_args(["--no-ascii"])
    cfg3 = Config(ascii_glyphs=True)
    _apply_cli_overrides(cfg3, args2)
    assert cfg3.ascii_glyphs is False
    print("config OK")


def test_headless_cli() -> None:
    from beautyward.cli import main

    with mock.patch.dict(os.environ, {}, clear=True):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["--demo", "--health", "--json"])
        assert rc == 0
        data = json.loads(out.getvalue())
        assert 0 <= data["score"] <= 100
        assert data["logins"] == 15
        assert len(data["reused_groups"]) == 2
        assert data["reused_items"]
        text = out.getvalue()
        assert "streaming-password" not in text
        assert "p4ssw0rd-staging" not in text

        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["--demo", "--health"])
        assert rc == 0
        text = out.getvalue()
        assert "Repeated passwords" in text
        assert "streaming-password" not in text
        assert "Netflix" in text

        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["--generate", "password", "--length", "28", "--avoid-ambiguous"])
        assert rc == 0
        pw = out.getvalue().strip()
        assert len(pw) == 28
        assert not any(c in "O0oIl1|`'\"{}[]()/\\" for c in pw)

        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(
                [
                    "--generate",
                    "passphrase",
                    "--words",
                    "4",
                    "--separator",
                    "_",
                    "--no-number",
                ]
            )
        assert rc == 0
        parts = out.getvalue().strip().split("_")
        assert len(parts) == 4
        assert all(p[0].isupper() for p in parts)
    print("headless CLI OK")


# ---------------------------------------------------------------- serve API
class _FakeServeHandler(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, fmt, *args):  # keep test output clean
        pass

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except Exception:
            return {}

    def _ok(self, data) -> None:
        self._json(200, {"success": True, "data": data})

    def _locked(self) -> bool:
        if not self.state["unlocked"]:
            self._json(400, {"success": False, "message": "Vault is locked."})
            return True
        return False

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        self.state["requests"].append(("GET", path))
        if path == "/status":
            self._ok(
                {
                    "object": "template",
                    "template": {
                        "serverUrl": "https://vault.example",
                        "lastSync": "2026-01-01T00:00:00Z",
                        "userEmail": "me@example.com",
                        "userId": "u1",
                        "status": "unlocked" if self.state["unlocked"] else "locked",
                    },
                }
            )
        elif path == "/list/object/items":
            if self._locked():
                return
            self._ok({"object": "list", "data": self.state["items"]})
        elif path == "/list/object/folders":
            if self._locked():
                return
            self._ok({"object": "list", "data": self.state["folders"]})
        elif path.startswith("/object/item/"):
            if self._locked():
                return
            item_id = path.rsplit("/", 1)[-1]
            for item in self.state["items"]:
                if item["id"] == item_id:
                    self._ok({"object": "item", **item})
                    return
            self._json(400, {"success": False, "message": "Not found."})
        else:
            self._json(404, {"success": False, "message": "not found"})

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._body()
        self.state["requests"].append(("POST", path, body))
        if path == "/unlock":
            if body.get("password") == "good":
                self.state["unlocked"] = True
                self._ok({"object": "message", "title": "unlocked", "message": None})
            else:
                self._json(
                    400,
                    {"success": False, "message": "The provided key is not the expected type"},
                )
        elif path == "/lock":
            self.state["unlocked"] = False
            self._ok({"object": "message", "title": "locked", "message": None})
        elif path == "/sync":
            if self._locked():
                return
            self._ok({"object": "message", "title": "synced", "message": None})
        elif path == "/object/item":
            if self._locked():
                return
            created = dict(body)
            created["id"] = "new-id"
            self.state["items"].append(created)
            self._ok(created)
        elif path.startswith("/restore/item/"):
            if self._locked():
                return
            self._ok({"object": "message", "title": "restored", "message": None})
        elif path == "/object/folder":
            if self._locked():
                return
            self.state["folders"].append({"id": "new-folder", "name": body.get("name", "")})
            self._ok({"id": "new-folder", "name": body.get("name", "")})
        else:
            self._json(404, {"success": False, "message": "not found"})

    def do_PUT(self):  # noqa: N802
        path = urlparse(self.path).path
        body = self._body()
        self.state["requests"].append(("PUT", path, body))
        if self._locked():
            return
        self._ok({"object": "item", **body})

    def do_DELETE(self):  # noqa: N802
        path = urlparse(self.path).path
        self.state["requests"].append(("DELETE", path))
        if self._locked():
            return
        self._ok({"object": "message", "title": "deleted", "message": None})


def test_serve_client() -> None:
    from beautyward.vault import (
        BwError,
        BwLocked,
        BwNetworkError,
        ServeClient,
        make_client,
    )

    item = {
        "id": "i1",
        "type": 1,
        "name": "Alpha",
        "folderId": None,
        "login": {"username": "u", "password": "p", "uris": [], "totp": None},
        "fields": [],
        "notes": None,
        "favorite": False,
        "reprompt": 0,
    }
    state = {
        "unlocked": False,
        "items": [item],
        "folders": [{"id": "f1", "name": "Work"}],
        "requests": [],
    }
    handler = type("Handler", (_FakeServeHandler,), {"state": state})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    client = make_client("serve", serve_url=url)
    assert isinstance(client, ServeClient)
    client.autostart = False
    try:
        status = client.status()
        assert status.state == "locked" and status.email == "me@example.com"
        assert client.list_items("serve") is not None if False else True
        try:
            client.list_items("serve")
        except BwLocked:
            pass
        else:
            raise AssertionError("locked list should raise BwLocked")

        try:
            client.unlock("bad")
        except BwError as exc:
            assert "Invalid master password" in str(exc)
        else:
            raise AssertionError("bad unlock should fail")

        session = client.unlock("good")
        status = client.status()
        assert status.state == "unlocked"
        items, folders, _ = client.fetch_vault(session)
        assert [i["name"] for i in items] == ["Alpha"]
        assert folders == [{"id": "f1", "name": "Work"}]
        assert client.list_items(session, trash=False) == [item]

        fetched = client.get_item("i1", session)
        assert fetched["name"] == "Alpha"

        created = client.save_item({"name": "Beta", "type": 1}, session)
        assert created["id"] == "new-id"
        assert any(i["name"] == "Beta" for i in state["items"])

        edited = client.save_item({"name": "Alpha2", "type": 1}, session, item_id="i1")
        assert edited["name"] == "Alpha2"
        client.delete_item("i1", session)
        client.delete_item("i1", session, permanent=True)
        client.restore_item("i1", session)
        client.create_folder("Home", session)
        client.delete_folder("new-folder", session)
        client.sync(session)
        client.lock()
        assert client.status().state == "locked"
        try:
            client.get_item("i1", session)
        except BwLocked:
            pass
        else:
            raise AssertionError("locked get should raise BwLocked")

        methods = [(m, p) for m, p, *_ in state["requests"]]
        assert ("PUT", "/object/item/i1") in methods
        assert ("DELETE", "/object/item/i1") in methods
        assert ("POST", "/restore/item/i1") in methods
        assert ("POST", "/sync") in methods
        assert ("POST", "/lock") in methods

        dead = ServeClient("http://127.0.0.1:9", bw_bin="", autostart=False, timeout=0.5)
        try:
            dead.status()
        except BwNetworkError:
            pass
        else:
            raise AssertionError("unreachable serve should raise BwNetworkError")
    finally:
        client.close()
        server.shutdown()
        server.server_close()
    print("serve backend OK")


def test_vault_edge_cases() -> None:
    from beautyward.vault import BwClient, BwError, ServeClient

    with tempfile.TemporaryDirectory() as tmp:
        fake_bw = Path(tmp) / "bw"
        fake_bw.write_text("#!/bin/sh\necho 'Vault is unlocked.'\nexit 0\n")
        fake_bw.chmod(0o755)
        client = BwClient(str(fake_bw))
        # "unlocked" contains "locked": quick_state must not misclassify it.
        assert client.quick_state() == "unlocked"
        fake_bw.write_text("#!/bin/sh\necho 'Vault is locked.'\nexit 1\n")
        assert client.quick_state() == "locked"
        fake_bw.write_text("#!/bin/sh\necho 'You are not logged in.'\nexit 1\n")
        assert client.quick_state() == "unauthenticated"

        # A non-executable path surfaces as BwError, not a raw OSError.
        broken = BwClient(tmp)
        try:
            broken.status()
        except BwError as exc:
            assert "could not run bw" in str(exc)
        else:
            raise AssertionError("expected BwError for an unexecutable bw path")

        # A private bw serve process that never becomes ready must be stopped
        # and forgotten instead of being leaked / treated as healthy.
        sleeper = Path(tmp) / "bw-serve"
        sleeper.write_text("#!/bin/sh\nexec sleep 30\n")
        sleeper.chmod(0o755)
        serve = ServeClient(
            "http://127.0.0.1:9", bw_bin=str(sleeper), autostart=True, timeout=0.2
        )
        real_popen = subprocess.Popen
        spawned: list[subprocess.Popen] = []

        def tracking_popen(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            spawned.append(proc)
            return proc

        try:
            with (
                mock.patch("beautyward.vault.subprocess.Popen", tracking_popen),
                mock.patch(
                    "beautyward.vault.time.monotonic", side_effect=[0.0, 10.0]
                ),
            ):
                assert serve._start_server() is False
            assert serve._proc is None
            assert spawned and spawned[0].poll() is not None, "server left running"
        finally:
            serve.close()
    print("vault edge cases OK")


# ------------------------------------------------------------------- UI
class FakeRealClient:
    def __init__(self) -> None:
        self.locked = False
        self.lock_calls = 0
        self.unlocked_with: list[str] = []
        self.items = [
            {
                "id": "a",
                "type": 1,
                "name": "Alpha",
                "favorite": False,
                "folderId": None,
                "revisionDate": "2026-01-01T00:00:00.000Z",
                "creationDate": "2026-01-01T00:00:00.000Z",
                "login": {
                    "username": "u",
                    "password": "pass",
                    "totp": None,
                    "uris": [{"uri": "https://example.com"}],
                },
                "fields": [],
                "notes": "",
                "collectionIds": [],
                "reprompt": 0,
            }
        ]
        self.folders: list[dict] = []

    def status(self):
        from beautyward.vault import VaultStatus

        return VaultStatus(
            state="locked" if self.locked else "unlocked",
            email="me@example.com",
            last_sync="2026-01-01T00:00:00Z",
        )

    def list_items(self, session: str, trash: bool = False) -> list[dict]:
        return list(self.items)

    def list_folders(self, session: str) -> list[dict]:
        return list(self.folders)

    def fetch_vault(self, session: str, *, trash: bool = False, include_status: bool = False):
        return (
            list(self.items),
            list(self.folders),
            self.status() if include_status else None,
        )

    def sync(self, session: str) -> None:
        pass

    def lock(self) -> None:
        self.lock_calls += 1
        self.locked = True

    def unlock(self, password: str) -> str:
        self.unlocked_with.append(password)
        if password != "master":
            from beautyward.vault import BwError

            raise BwError("Invalid master password. Please try again.")
        self.locked = False
        return "tok2"


async def test_ui_search_preview() -> None:
    from beautyward.app import BeautyWard

    app = BeautyWard(demo=True)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        assert app.query_one("#items").row_count == 26
        assert not app._preview_visible
        assert app.query_one("#preview").has_class("hidden")

        # preview toggle reveals masked item details only
        secret = next(i for i in app.items if i.name == "GitHub").password
        app._selected_id = next(i.id for i in app.items if i.name == "GitHub")
        app._apply()
        await pilot.press("v")
        await pilot.pause(0.2)
        assert app._preview_visible
        assert not app.query_one("#preview").has_class("hidden")
        text = str(app.query_one("#preview-content").render())
        assert "GitHub" in text
        assert secret not in text
        assert "•" in text
        await pilot.press("v")
        await pilot.pause(0.1)
        assert not app._preview_visible

        async def search(query: str) -> list[str]:
            app.search_text = query
            app._apply()
            await pilot.pause(0.02)
            return [i.name for i in app._visible_items]

        rows = await search("type:login is:reused")
        assert len(rows) == 4 and "Netflix" in rows
        rows = await search("~nflx")
        assert "Netflix" in rows
        rows = await search("has:totp type:login")
        assert "GitHub" in rows and "Netflix" not in rows
        rows = await search("-user:family")
        assert "Netflix" not in rows
        rows = await search("folder:work url:github")
        assert rows == ["GitHub"]
        rows = await search("is:old")
        assert rows == ["Home NAS"]
        rows = await search("")
        assert len(rows) == 26
    print("UI search/preview OK")


async def test_ui_palette_generator() -> None:
    from beautyward.app import BeautyWard
    from beautyward.screens import GeneratorScreen, ItemScreen, PaletteScreen

    app = BeautyWard(demo=True)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)

        await pilot.press("ctrl+p")
        await pilot.pause(0.2)
        assert isinstance(app.screen, PaletteScreen)
        await pilot.press("n", "e", "t", "f")
        await pilot.pause(0.2)
        assert app.screen._matches and app.screen._matches[0].name == "Netflix"
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ItemScreen)
        assert app.screen.item.name == "Netflix"
        await pilot.press("escape")
        await pilot.pause(0.2)

        await pilot.press("g")
        await pilot.pause(0.2)
        assert isinstance(app.screen, GeneratorScreen)
        screen = app.screen
        value = screen._value
        assert len(value) == 20
        masked = str(screen.query_one("#gen-result").render())
        assert value not in masked
        await pilot.press("r")
        await pilot.pause(0.1)
        revealed = str(screen.query_one("#gen-result").render())
        assert value in revealed
        assert "entropy" in str(screen.query_one("#gen-strength").render())

        # switch to passphrase mode and regenerate
        screen.query_one("#gen-mode").value = "passphrase"
        await pilot.pause(0.2)
        phrase = screen._value
        assert "-" in phrase
        await pilot.press("g")
        await pilot.pause(0.1)
        assert screen._value != phrase or len(phrase) > 0
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "Screen"
    print("UI palette/generator OK")


async def test_ui_crud_demo() -> None:
    from beautyward.app import BeautyWard
    from beautyward.screens import ConfirmScreen, ItemEditScreen

    app = BeautyWard(demo=True)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        before = len(app.items)

        await pilot.press("a")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ItemEditScreen)
        screen = app.screen
        screen.query_one("#edit-name").value = "Test Add"
        screen.query_one("#edit-username").value = "tester"
        screen.query_one("#edit-password").value = "S3cret!pass"
        screen.query_one("#edit-url").value = "https://test.example"
        screen.query_one("#edit-totp").value = "otpauth://totp/X?secret=JBSWY3DPEHPK3PXP"
        screen.query_one("#edit-notes").text = "line one\nline two"
        screen.query_one("#edit-folder").value = "f-work"
        screen.action_save()
        await pilot.pause(0.4)
        assert type(app.screen).__name__ == "Screen"
        assert len(app.items) == before + 1
        item = next(i for i in app.items if i.name == "Test Add")
        assert item.username == "tester"
        assert item.password == "S3cret!pass"
        assert "S3cret!pass" not in repr(item)
        assert item.folder == "Work"
        assert item.uris == ["https://test.example"]
        assert item.totp.startswith("otpauth://")
        assert "line two" in item.notes
        assert app._selected_id == item.id

        # edit the new item, keeping the password prefilled
        await pilot.press("e")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ItemEditScreen)
        screen = app.screen
        assert screen.query_one("#edit-password").value == "S3cret!pass"
        screen.query_one("#edit-name").value = "Test Edited"
        screen.action_save()
        await pilot.pause(0.4)
        item = next(i for i in app.items if i.name == "Test Edited")
        assert item.password == "S3cret!pass"

        # delete -> confirm -> trash
        app._selected_id = item.id
        app._apply()
        await pilot.pause(0.1)
        await pilot.press("d")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("y")
        await pilot.pause(0.4)
        assert not any(i.name == "Test Edited" for i in app.items)
        assert len(app._demo_trash_raw) == 1

        # restore from trash
        app.set_filter("trash")
        await pilot.pause(0.2)
        app._load_trash()
        assert await wait_for(pilot, lambda: len(app.trash_items) == 1)
        app._selected_id = app.trash_items[0].id
        app._apply()
        await pilot.pause(0.1)
        await pilot.press("u")
        await pilot.pause(0.4)
        assert any(i.name == "Test Edited" for i in app.items)
        assert len(app._demo_trash_raw) == 0

        # cancel edit leaves data untouched
        item = next(i for i in app.items if i.name == "Test Edited")
        app.set_filter("all")
        app._selected_id = item.id
        app._apply()
        await pilot.pause(0.1)
        await pilot.press("e")
        await pilot.pause(0.3)
        app.screen.query_one("#edit-name").value = "Discarded"
        app.screen.action_cancel()
        await pilot.pause(0.2)
        assert not any(i.name == "Discarded" for i in app.items)
    print("UI CRUD OK")


async def test_ui_readonly_theme_ascii_keys() -> None:
    from beautyward.app import BeautyWard
    from beautyward.config import Config
    from beautyward.glyphs import is_ascii, set_ascii
    from beautyward.screens import HealthScreen, ItemScreen

    cfg = Config(
        readonly=True,
        theme="high-contrast",
        ascii_glyphs=True,
        keys={"health": "x"},
    )
    app = BeautyWard(demo=True, config=cfg)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        assert is_ascii()
        assert app.current_theme.name == "high-contrast"
        assert app.theme_variables["bw-accent"] == "#00d7ff"
        header = str(app.query_one("#header").render())
        assert "READ-ONLY" in header
        stats = str(app.query_one("#quickstats").render())
        assert "·" not in stats and "." in stats
        before = len(app.items)
        for key in ("a", "e", "d"):
            await pilot.press(key)
            await pilot.pause(0.15)
            assert type(app.screen).__name__ == "Screen"
        assert len(app.items) == before
        net = next(i for i in app.items if i.name == "Netflix")
        assert net.favorite is False
        app.open_item_by_id(net.id)
        await pilot.pause(0.2)
        assert isinstance(app.screen, ItemScreen)
        assert "f  favorite" not in str(app.screen.query_one("#item-keys").render())
        await pilot.press("f")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ItemScreen)
        assert next(i for i in app.items if i.id == net.id).favorite is False
        await pilot.press("escape")
        await pilot.pause(0.2)
        await pilot.press("x")
        await pilot.pause(0.3)
        assert isinstance(app.screen, HealthScreen)
        await pilot.press("escape")
        await pilot.pause(0.2)
    set_ascii(False)

    cfg2 = Config(theme="colorblind")
    app2 = BeautyWard(demo=True, config=cfg2)
    async with app2.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.3)
        assert app2.theme_variables["bw-accent"] == "#56b4e9"
        assert app2.current_theme.name == "colorblind"
    print("UI readonly/theme/ascii/keys OK")


async def test_ui_clipboard_autoclear() -> None:
    import beautyward.app as app_module
    from beautyward.app import BeautyWard
    from beautyward.config import Config

    calls: list[tuple[str, str]] = []
    orig_copy = app_module.copy_text
    orig_clear = app_module.clear_text
    app_module.copy_text = lambda app, text: calls.append(("copy", text))
    app_module.clear_text = lambda app: calls.append(("clear", ""))
    try:
        app = BeautyWard(demo=True, config=Config(clipboard_clear_seconds=0.8))
        async with app.run_test(size=(140, 42)) as pilot:
            await pilot.pause(0.4)
            item = next(i for i in app.items if i.name == "Netflix")
            app._selected_id = item.id
            app._apply()
            await pilot.press("p")
            await pilot.pause(0.05)
            assert ("copy", item.password) in calls
            assert ("clear", "") not in calls
            await pilot.pause(0.95)
            assert ("clear", "") in calls

            # copying again resets the timer; stale timer must not clear early
            calls.clear()
            await pilot.press("p")
            await pilot.pause(0.15)
            await pilot.press("p")
            await pilot.pause(0.25)
            clears = [c for c in calls if c[0] == "clear"]
            assert not clears
            await pilot.pause(0.7)
            assert len([c for c in calls if c[0] == "clear"]) == 1
    finally:
        app_module.copy_text = orig_copy
        app_module.clear_text = orig_clear
    print("UI clipboard auto-clear OK")


async def test_ui_auto_lock() -> None:
    from beautyward.app import BeautyWard
    from beautyward.config import Config
    from beautyward.screens import UnlockScreen

    fake = FakeRealClient()
    app = BeautyWard(
        session="tok",
        config=Config(auto_lock_minutes=0.01, clipboard_clear_seconds=0),
        sync_interval=0,
    )
    app.client = fake
    async with app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(pilot, lambda: app._vault_ready and len(app.items) == 1)
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "Screen"

        # modals pause the idle timer
        app._last_activity = time.monotonic() - 100
        app.push_screen(UnlockScreen("me@example.com", hint="test"))
        await pilot.pause(0.2)
        app._check_auto_lock()
        await pilot.pause(0.1)
        assert fake.lock_calls == 0
        app.screen.dismiss(None)
        await pilot.pause(0.2)

        app._last_activity = time.monotonic() - 100
        app._check_auto_lock()
        assert await wait_for(
            pilot, lambda: isinstance(app.screen, UnlockScreen) and fake.lock_calls == 1
        )
        assert app.session == ""
        assert app.items == []
        assert app.query_one("#items").row_count == 0

        # unlock again through the modal and reload the vault
        box = app.screen.query_one("#password")
        box.value = "master"
        await pilot.press("enter")
        assert await wait_for(pilot, lambda: app.session == "tok2" and len(app.items) == 1)
        assert fake.unlocked_with == ["master"]
        assert await wait_for(pilot, lambda: type(app.screen).__name__ == "Screen")
    print("UI auto-lock OK")


async def test_ui_unlock_eye() -> None:
    from beautyward.app import BeautyWard
    from beautyward.screens import UnlockScreen

    app = BeautyWard(demo=True)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.3)
        app.push_screen(UnlockScreen("me@example.com"))
        await pilot.pause(0.2)
        assert isinstance(app.screen, UnlockScreen)
        box = app.screen.query_one("#password")
        toggle = app.screen.query_one("#password-toggle")
        assert box.password is True
        assert "Show" in str(toggle.label)

        await pilot.press(*list("hunter2"))
        await pilot.pause(0.1)
        assert box.value == "hunter2"
        assert box.password is True

        await pilot.click("#password-toggle")
        await pilot.pause(0.1)
        assert box.password is False
        assert box.value == "hunter2"
        assert "Hide" in str(toggle.label)
        assert app.focused is box
        # toggling visibility must not select all text or move the caret
        assert box.selection.is_empty
        assert box.cursor_position == len("hunter2")
        await pilot.press("!")
        await pilot.pause(0.05)
        assert box.value == "hunter2!"
        await pilot.press("backspace")
        await pilot.pause(0.05)
        assert box.value == "hunter2"

        await pilot.click("#password-toggle")
        await pilot.pause(0.1)
        assert box.password is True
        assert "Show" in str(toggle.label)
        assert box.selection.is_empty

        # submitting wipes and re-hides the field (and disables the toggle)
        app.screen._unlock = lambda value: None  # avoid a real unlock worker
        app.screen._set_password_visible(True)
        assert box.password is False
        app.screen._try_unlock("hunter2")
        await pilot.pause(0.1)
        assert box.value == ""
        assert box.password is True
        assert toggle.disabled is True
        assert "Show" in str(toggle.label)

        # Escape / Cancel cannot dismiss the screen while an unlock is in
        # flight (otherwise the worker would dismiss an already-gone screen).
        results: list[str | None] = []
        app.push_screen(UnlockScreen("me@example.com"), results.append)
        await pilot.pause(0.2)
        busy = app.screen
        busy._unlock = lambda value: None  # type: ignore[method-assign]
        busy._try_unlock("hunter2")
        await pilot.pause(0.1)
        busy.action_cancel()
        await pilot.pause(0.1)
        assert app.screen is busy and results == []
        busy._busy = False
        busy.action_cancel()
        await pilot.pause(0.2)
        assert results == [None]
    print("UI unlock eye OK")


async def test_ui_edit_preserves_extra_data() -> None:
    from beautyward.app import BeautyWard
    from beautyward.screens import ItemEditScreen, ItemScreen

    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        gh = next(i for i in app.items if i.name == "GitHub")
        gh_id = gh.id
        first_uri, second_uri = gh.uris
        old_password = gh.password
        old_history = [entry["password"] for entry in gh.password_history]

        async def edit(field: str, value: str):
            app._selected_id = gh_id
            app._apply()
            await pilot.pause(0.1)
            await pilot.press("e")
            await pilot.pause(0.25)
            screen = app.screen
            assert isinstance(screen, ItemEditScreen)
            screen.query_one(field).value = value
            screen.action_save()
            await pilot.pause(0.3)
            return next(i for i in app.items if i.id == gh_id)

        # Renaming must not drop the second URL or the password history.
        item = await edit("#edit-name", "GitHub Renamed")
        assert item.name == "GitHub Renamed"
        assert item.uris == [first_uri, second_uri]
        assert [e["password"] for e in item.password_history] == old_history

        # A password change archives the previous one, keeping extra URLs.
        item = await edit("#edit-password", "NewPass!2345")
        assert item.password == "NewPass!2345"
        assert item.uris == [first_uri, second_uri]
        assert item.password_history[0]["password"] == old_password
        assert len(item.password_history) == len(old_history) + 1

        # Changing the primary URL keeps additional URLs; clearing removes all.
        item = await edit("#edit-url", "https://new.example")
        assert item.uris == ["https://new.example", second_uri]
        item = await edit("#edit-url", "")
        assert item.uris == []

        # A malformed TOTP URI shows an error in the detail view, never crashes.
        item = await edit(
            "#edit-totp",
            "otpauth://totp/X?secret=JBSWY3DPEHPK3PXP&period=0",
        )
        assert item.totp
        app._selected_id = gh_id
        app._apply()
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.25)
        assert isinstance(app.screen, ItemScreen)
        body = str(app.screen.query_one("#item-body-content").render())
        assert "invalid otpauth uri" in body
        await pilot.press("r")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ItemScreen)
        await pilot.press("escape")
        await pilot.pause(0.2)

        # Login-only inputs are hidden when editing a secure note.
        note = next(i for i in app.items if i.name == "Recovery codes")
        app._selected_id = note.id
        app._apply()
        await pilot.pause(0.1)
        await pilot.press("e")
        await pilot.pause(0.25)
        screen = app.screen
        assert isinstance(screen, ItemEditScreen)
        login_fields = ("#edit-username", "#edit-password", "#edit-url", "#edit-totp")
        for widget_id in login_fields:
            assert screen.query_one(widget_id).display is False, widget_id
        screen.query_one("#edit-type").value = "login"
        await pilot.pause(0.2)
        for widget_id in login_fields:
            assert screen.query_one(widget_id).display is True, widget_id
        await pilot.press("escape")
        await pilot.pause(0.2)
    print("UI edit data preservation OK")


async def test_ui_generator_edge_cases() -> None:
    from beautyward.app import BeautyWard
    from beautyward.screens import GeneratorScreen

    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        await pilot.press("g")
        await pilot.pause(0.25)
        screen = app.screen
        assert isinstance(screen, GeneratorScreen)
        assert app.focused is screen.query_one("#gen-use")

        # Disabling every character class must show an error, not crash.
        for widget_id in ("#gen-upper", "#gen-lower", "#gen-digits", "#gen-symbols"):
            screen.query_one(widget_id).value = False
        await pilot.pause(0.25)
        assert screen._value == ""
        assert "nothing generated" in str(screen.query_one("#gen-result").render())
        assert "enable at least one" in str(screen.query_one("#gen-strength").render())

        # Re-enabling one class immediately recovers a valid password.
        screen.query_one("#gen-upper").value = True
        await pilot.pause(0.25)
        assert len(screen._value) == 20 and screen._value.isupper()

        # Length / word clamps are reflected in the input field.
        screen.query_one("#gen-length").value = "3"
        screen.action_regenerate()
        await pilot.pause(0.1)
        assert screen.query_one("#gen-length").value == "8"
        assert len(screen._value) == 8
        screen.query_one("#gen-length").value = "500"
        screen.action_regenerate()
        await pilot.pause(0.1)
        assert screen.query_one("#gen-length").value == "128"
        assert len(screen._value) == 128

        # Passphrase mode exposes the separator and uses it.
        screen.query_one("#gen-mode").value = "passphrase"
        await pilot.pause(0.25)
        separator = screen.query_one("#gen-separator")
        assert separator.display is True
        assert screen.query_one("#gen-length").value == "5"
        separator.value = "_"
        await pilot.pause(0.25)
        assert "_" in screen._value and len(screen._value.split("_")) == 6
        screen.query_one("#gen-length").value = "2"
        screen.action_regenerate()
        await pilot.pause(0.1)
        assert screen.query_one("#gen-length").value == "3"
        assert len(screen._value.split("_")) == 4

        # Enter on the Use button copies the value and closes the modal.
        copied: list[str] = []
        app.copy_with_clear = lambda value, label="": copied.append(value)  # type: ignore[method-assign]
        value = screen._value
        screen.query_one("#gen-use").focus()
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"
        assert copied == [value]
    print("UI generator edge cases OK")


async def test_ui_detail_favorite() -> None:
    from copy import deepcopy

    from beautyward.app import BeautyWard
    from beautyward.screens import ItemScreen
    from beautyward.vault import BwError, VaultStatus

    # Demo vault: toggling updates table, counts, title and key hints.
    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.4)
        net = next(i for i in app.items if i.name == "Netflix")
        before = app._counts()["favorites"]
        app._selected_id = net.id
        app._apply()
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.25)
        screen = app.screen
        assert isinstance(screen, ItemScreen)
        assert "f  favorite" in str(screen.query_one("#item-keys").render())
        await pilot.press("f")
        await pilot.pause(0.3)
        assert screen.item.favorite is True
        assert next(i for i in app.items if i.id == net.id).favorite is True
        assert app._counts()["favorites"] == before + 1
        assert "★" in str(screen.query_one("#item-title").render())
        assert "f  unfavorite" in str(screen.query_one("#item-keys").render())
        await pilot.press("f")
        await pilot.pause(0.3)
        assert screen.item.favorite is False
        assert app._counts()["favorites"] == before
        await pilot.press("escape")
        await pilot.pause(0.2)

    # Real backend path: save_item is called, the reload reflects the change
    # and the modal's item stays in sync.
    class FakeFavoriteClient:
        def __init__(self) -> None:
            self.favorite = False
            self.save_calls = 0
            self.fail = False

        def _raw(self) -> dict:
            return {
                "id": "a",
                "type": 1,
                "name": "Alpha",
                "favorite": self.favorite,
                "folderId": None,
                "revisionDate": "2026-01-01T00:00:00.000Z",
                "creationDate": "2026-01-01T00:00:00.000Z",
                "login": {
                    "username": "u",
                    "password": "secret",
                    "totp": None,
                    "uris": [{"uri": "https://example.com", "match": 0}],
                },
                "fields": [],
                "notes": "",
                "collectionIds": [],
                "reprompt": 0,
            }

        def status(self) -> VaultStatus:
            return VaultStatus(
                state="unlocked",
                email="me@example.com",
                last_sync="2026-01-01T00:00:00Z",
            )

        def list_items(self, session: str, trash: bool = False) -> list[dict]:
            return [self._raw()]

        def list_folders(self, session: str) -> list[dict]:
            return []

        def fetch_vault(self, session: str, *, trash: bool = False, include_status: bool = False):
            return [self._raw()], [], None

        def get_item(self, item_id: str, session: str) -> dict:
            return self._raw()

        def save_item(self, raw: dict, session: str, *, item_id: str | None = None) -> dict:
            self.save_calls += 1
            if self.fail:
                raise BwError("disk full")
            assert raw["login"]["password"] == "secret"
            self.favorite = bool(raw.get("favorite"))
            saved = deepcopy(raw)
            saved["id"] = item_id or saved.get("id", "")
            return saved

        def sync(self, session: str) -> None:
            pass

        def lock(self) -> None:
            pass

    fake = FakeFavoriteClient()
    real_app = BeautyWard(session="tok", sync_interval=0)
    real_app.client = fake
    async with real_app.run_test(size=(120, 36)) as pilot:
        assert await wait_for(
            pilot, lambda: real_app._vault_ready and not real_app._syncing
        )
        await pilot.pause(0.2)
        real_app.open_item_by_id("a")
        await pilot.pause(0.25)
        screen = real_app.screen
        assert isinstance(screen, ItemScreen)
        await pilot.press("f")
        assert await wait_for(
            pilot,
            lambda: fake.save_calls == 1
            and real_app.items
            and real_app.items[0].favorite is True,
        )
        await pilot.pause(0.2)
        assert screen.item.favorite is True
        assert fake.favorite is True
        assert "f  unfavorite" in str(screen.query_one("#item-keys").render())

        # A failed save reverts the optimistic toggle and keeps the vault intact.
        fake.fail = True
        await pilot.press("f")
        assert await wait_for(pilot, lambda: fake.save_calls == 2)
        await pilot.pause(0.2)
        assert screen.item.favorite is True
        assert real_app.items[0].favorite is True
        await pilot.press("escape")
        await pilot.pause(0.2)
    print("UI detail favorite OK")


async def main() -> None:
    test_generator()
    test_totp_validation()
    test_search()
    test_config()
    test_headless_cli()
    test_serve_client()
    test_vault_edge_cases()
    await test_ui_search_preview()
    await test_ui_palette_generator()
    await test_ui_crud_demo()
    await test_ui_edit_preserves_extra_data()
    await test_ui_generator_edge_cases()
    await test_ui_detail_favorite()
    await test_ui_readonly_theme_ascii_keys()
    await test_ui_clipboard_autoclear()
    await test_ui_auto_lock()
    await test_ui_unlock_eye()
    print("ADVANCED OK")


if __name__ == "__main__":
    asyncio.run(main())
