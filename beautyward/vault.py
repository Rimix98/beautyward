"""Thin wrapper around the official ``bw`` command line client.

All subprocess work lives here so the UI can call blocking functions from a
worker thread without worrying about the protocol.
"""

from __future__ import annotations

import atexit
import base64
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

__all__ = [
    "BwError",
    "BwNotFound",
    "BwLocked",
    "BwUnauthenticated",
    "BwNetworkError",
    "BwPremiumRequired",
    "BwArchiveUnavailable",
    "VaultStatus",
    "BwClient",
    "ServeClient",
    "make_client",
    "is_network_error",
]

_PASSWORD_ENV = "BEAW_MASTER_PASSWORD"

# substrings that identify a failure of bw to talk to the server (as opposed to
# an authentication / vault problem)
_NETWORK_MARKERS = (
    "fetcherror",
    "unable to fetch serverconfig",
    "request to https://",
    "request to http://",
    "econnrefused",
    "econnreset",
    "econnaborted",
    "etimedout",
    "enotfound",
    "eai_again",
    "ehostunreach",
    "enetunreach",
    "getaddrinfo",
    "network unreachable",
    "no route to host",
    "socket hang up",
    "network error",
    "connection refused",
    "connection reset",
    "connection terminated",
    "unable to resolve",
    "request timed out",
    "timed out",
    "timeout",
    "certificate",
    "self signed",
    "proxy",
)


def is_network_error(message: str) -> bool:
    """True when *message* looks like bw failing to reach the server."""
    low = (message or "").lower()
    return any(marker in low for marker in _NETWORK_MARKERS)


def _ipv6_unreachable(host: str, port: int = 443, timeout: float = 2.0) -> bool:
    """True when *host* has an AAAA record that cannot be connected to.

    Cheap (a failed connect returns immediately with "network unreachable")
    and it never touches IPv4, so it cannot itself cause a delay when the
    network is fine.
    """
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return False  # no IPv6 at all -> nothing to prefer
    if not infos:
        return False
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(infos[0][4])
    except OSError:
        return True
    finally:
        sock.close()
    return False


class BwError(RuntimeError):
    """Any failure coming from the bw CLI."""


class BwNotFound(BwError):
    """The bw executable is not installed / not on PATH."""


class BwLocked(BwError):
    """The vault is locked and no usable session key was supplied."""


class BwUnauthenticated(BwError):
    """bw has never been logged in on this machine."""


class BwNetworkError(BwError):
    """bw could not reach the Bitwarden server (offline, proxy, IPv6, ...)."""


class BwPremiumRequired(BwError):
    """Archiving needs a Bitwarden Premium account / organization."""


class BwArchiveUnavailable(BwError):
    """The installed bw CLI / server does not expose the archive feature."""


def _translate_archive_error(exc: BwError, *, serve: bool = False) -> BwError:
    """Map raw bw archive errors to helpful, stable exceptions."""
    text = str(exc)
    low = text.lower()
    premium_markers = (
        "premium status is required",
        "premium is required",
        "premium required",
        "premium subscription",
        "premium account",
        "premium membership",
        "premium feature",
        "premium plan",
        "upgrade to premium",
        "upgrade your account",
    )
    if any(marker in low for marker in premium_markers) or (
        "premium" in low
        and any(word in low for word in ("required", "only", "upgrade", "subscription"))
    ):
        return BwPremiumRequired(
            "Bitwarden Premium is required to archive items"
        )
    if any(
        marker in low
        for marker in (
            "invalid command",
            "unknown command",
            "invalid option",
            "unknown option",
            "unknown argument",
            "unexpected option",
            "unexpected argument",
            "not a valid command",
            "not supported",
            "not support",
            "unsupported",
            "feature flag",
            "archive is not available",
        )
    ):
        return BwArchiveUnavailable(
            "Archive is not available in this Bitwarden CLI (premium account "
            "and the archive feature flag are required)"
        )
    if serve and (
        "(404)" in low
        or "(405)" in low
        or "not found" in low
        or "/archive/" in low and "failed" in low
    ):
        return BwArchiveUnavailable(
            "Archive is not available on this bw serve instance (premium "
            "account and the archive feature flag are required)"
        )
    return exc


@dataclass(slots=True)
class VaultStatus:
    state: str  # "unlocked" | "locked" | "unauthenticated"
    server_url: str = ""
    email: str = ""
    user_id: str = ""
    last_sync: str = ""

    @property
    def ok(self) -> bool:
        return self.state == "unlocked"


class BwClient:
    """Talks to the Bitwarden CLI."""

    # CLI subprocesses are the slow path; ServeClient flips this to True so
    # the app may fetch /status in the same parallel batch as the vault.
    status_is_fast = False

    def __init__(self, bw_bin: str | None = None, timeout: float = 60.0) -> None:
        self.bw_bin = bw_bin or os.environ.get("BEAW_BW_BIN") or shutil.which("bw") or ""
        self.timeout = timeout
        self.forced_ipv4 = False
        self.dns_mode = os.environ.get("BEAW_DNS", "auto").strip().lower()
        if not self.bw_bin:
            raise BwNotFound(
                "the 'bw' executable was not found - install the Bitwarden CLI "
                "or point BEAW_BW_BIN at it"
            )

    # ------------------------------------------------------------------- dns
    def prefer_ipv4(self, server_url: str) -> bool:
        """Make bw's Node runtime resolve IPv4 first when IPv6 is broken here.

        On a machine with a broken IPv6 route the CLI can pick the AAAA record
        and die with ``FetchError`` before it ever tries IPv4.  Controlled with
        ``BEAW_DNS=auto|ipv4first|system`` (default ``auto``).
        """
        if self.forced_ipv4 or self.dns_mode in ("system", "off", ""):
            return self.forced_ipv4
        from urllib.parse import urlparse

        parsed = urlparse(server_url or "")
        host = parsed.hostname
        if not host:
            return False
        port = parsed.port or (443 if parsed.scheme != "http" else 80)
        if self.dns_mode in ("ipv4", "ipv4first"):
            self.forced_ipv4 = True
        else:
            self.forced_ipv4 = _ipv6_unreachable(host, port)
        return self.forced_ipv4

    # ------------------------------------------------------------- low level
    def _run(
        self,
        *args: str,
        password: str | None = None,
        timeout: float | None = None,
    ) -> str:
        env = self._env(password)
        argv = [self.bw_bin, "--nointeraction", *args]
        if password is not None:
            # --passwordenv belongs to the subcommand (bw unlock --passwordenv X),
            # not to the root command, so it must follow the subcommand name.
            insert_at = 3 if args else 2
            argv[insert_at:insert_at] = ["--passwordenv", _PASSWORD_ENV]
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                env=env,
                stdin=subprocess.DEVNULL,  # never hang on an interactive prompt
                timeout=timeout or self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:  # pragma: no cover - defensive
            raise BwNotFound(str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise BwError(f"bw {' '.join(args)} timed out") from exc
        except OSError as exc:
            raise BwError(f"could not run bw: {exc}") from exc

        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        if proc.returncode != 0:
            detail = stderr or stdout
            if is_network_error(detail):
                raise BwNetworkError(detail)
            low = detail.lower()
            if "logged out" in low or "unauthenticated" in low or "no session" in low:
                raise BwUnauthenticated(detail)
            if "locked" in low or "session" in low and "invalid" in low:
                raise BwLocked(detail)
            raise BwError(detail or f"bw {' '.join(args)} failed (exit {proc.returncode})")
        return proc.stdout

    def _env(self, password: str | None = None) -> dict[str, str]:
        env = dict(os.environ)
        if password is not None:
            env[_PASSWORD_ENV] = password
        if self.forced_ipv4 and "dns-result-order" not in os.environ.get(
            "NODE_OPTIONS", ""
        ):
            base = os.environ.get("NODE_OPTIONS", "").strip()
            env["NODE_OPTIONS"] = f"{base} --dns-result-order=ipv4first".strip()
        return env

    def quick_state(self) -> str:
        """Check locked/unauthenticated quickly via ``bw unlock --check``.

        ``bw status`` also waits for the server config retrieval, which can
        take seconds on a cold/offline start.  ``unlock --check`` only looks at
        the local auth state and is returned as ``""`` when unavailable so
        callers can fall back to :meth:`status`.
        """
        argv = [self.bw_bin, "--nointeraction", "unlock", "--check"]
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                env=self._env(),
                stdin=subprocess.DEVNULL,
                timeout=min(self.timeout, 10.0),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        detail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).lower()
        if "not logged in" in detail or "unauthenticated" in detail:
            return "unauthenticated"
        # Check "unlocked" before "locked": the former contains the latter.
        if "unlocked" in detail:
            return "unlocked"
        if "locked" in detail:
            return "locked"
        if proc.returncode == 0:
            return "unlocked"
        return ""

    def quick_email(self) -> str:
        """Read the active account email from bw's local data file, if present.

        Purely cosmetic (used for the header / unlock prompt) and avoids a slow
        ``bw status`` subprocess just to learn the email address.
        """
        import pathlib

        candidates = []
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        if xdg:
            candidates.append(pathlib.Path(xdg) / "Bitwarden CLI" / "data.json")
        candidates.append(pathlib.Path.home() / ".config" / "Bitwarden CLI" / "data.json")
        for path in candidates:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            active = str(raw.get("global_account_activeAccountId") or "")
            accounts = raw.get("global_account_accounts")
            if not active or not isinstance(accounts, dict):
                continue
            account = accounts.get(active)
            if isinstance(account, dict) and account.get("email"):
                return str(account["email"])
        return ""

    # ------------------------------------------------------------ public API
    def status(self) -> VaultStatus:
        out = self._run("status").strip()
        try:
            raw: dict[str, Any] = json.loads(out)
        except json.JSONDecodeError as exc:
            raise BwError(f"unexpected bw status output: {out!r}") from exc
        status = VaultStatus(
            state=str(raw.get("status", "unknown")),
            server_url=str(raw.get("serverUrl", "")),
            email=str(raw.get("userEmail", "")),
            user_id=str(raw.get("userId", "")),
            last_sync=str(raw.get("lastSync", "")),
        )
        # we now know which host bw will talk to -> check IPv6 before any
        # request that actually needs the network
        self.prefer_ipv4(status.server_url)
        return status

    def unlock(self, password: str) -> str:
        """Unlock the vault and return a fresh session key."""
        try:
            out = self._run("unlock", "--raw", password=password).strip()
        except BwError as exc:
            # newer bw versions report a wrong master password as a crypto error
            low = str(exc).lower()
            if any(
                marker in low
                for marker in (
                    "decryption operation failed",
                    "not the expected type",
                    "invalid master password",
                    "incorrect master password",
                )
            ):
                raise BwError("Invalid master password. Please try again.") from exc
            raise
        if not out:
            raise BwError("bw unlock returned an empty session key")
        return out

    def list_items(
        self,
        session: str,
        *,
        trash: bool = False,
        archived: bool = False,
    ) -> list[dict[str, Any]]:
        args = ["list", "items", "--session", session]
        if trash:
            args.append("--trash")
        if archived:
            args.append("--archived")
        out = self._run(*args)
        try:
            data = json.loads(out)
        except json.JSONDecodeError as exc:
            raise BwError("bw list items returned invalid JSON") from exc
        if not isinstance(data, list):
            raise BwError("bw list items did not return an array")
        return data

    def list_folders(self, session: str) -> list[dict[str, Any]]:
        out = self._run("list", "folders", "--session", session)
        try:
            data = json.loads(out)
        except json.JSONDecodeError as exc:
            raise BwError("bw list folders returned invalid JSON") from exc
        return data if isinstance(data, list) else []

    def sync(self, session: str) -> None:
        self._run("sync", "--session", session, timeout=180.0)

    def lock(self) -> None:
        """Lock the vault and destroy the session key on this machine."""
        self._run("lock")

    def get_item(self, item_id: str, session: str) -> dict[str, Any]:
        out = self._run("get", "item", item_id, "--session", session)
        try:
            data = json.loads(out)
        except json.JSONDecodeError as exc:
            raise BwError("bw get item returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise BwError("bw get item did not return an object")
        return data

    @staticmethod
    def _encode_json(raw: dict[str, Any]) -> str:
        payload = json.dumps(raw, ensure_ascii=False).encode("utf-8")
        return base64.b64encode(payload).decode("ascii")

    def create_item(self, raw: dict[str, Any], session: str) -> dict[str, Any]:
        out = self._run(
            "create", "item", self._encode_json(raw), "--session", session
        )
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return raw
        return data if isinstance(data, dict) else raw

    def edit_item(
        self, item_id: str, raw: dict[str, Any], session: str
    ) -> dict[str, Any]:
        out = self._run(
            "edit", "item", item_id, self._encode_json(raw), "--session", session
        )
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return raw
        return data if isinstance(data, dict) else raw

    def save_item(
        self,
        raw: dict[str, Any],
        session: str,
        *,
        item_id: str | None = None,
    ) -> dict[str, Any]:
        if item_id:
            return self.edit_item(item_id, raw, session)
        return self.create_item(raw, session)

    def delete_item(
        self, item_id: str, session: str, *, permanent: bool = False
    ) -> None:
        args = ["delete", "item", item_id, "--session", session]
        if permanent:
            args.append("--permanent")
        self._run(*args)

    def restore_item(self, item_id: str, session: str) -> None:
        """Restore an item from Trash (or unarchive an archived item)."""
        self._run("restore", "item", item_id, "--session", session)

    def archive_item(self, item_id: str, session: str) -> None:
        """Archive an item (Bitwarden Premium + archive feature flag)."""
        try:
            self._run("archive", "item", item_id, "--session", session)
        except BwError as exc:
            translated = _translate_archive_error(exc)
            if translated is not exc:
                raise translated from exc
            raise

    def unarchive_item(self, item_id: str, session: str) -> None:
        """Unarchive an item (``bw restore item`` handles archived ciphers)."""
        self.restore_item(item_id, session)

    def create_folder(self, name: str, session: str) -> dict[str, Any]:
        encoded = self._encode_json({"name": name})
        out = self._run("create", "folder", encoded, "--session", session)
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return {"name": name}
        return data if isinstance(data, dict) else {"name": name}

    def delete_folder(self, folder_id: str, session: str) -> None:
        self._run("delete", "folder", folder_id, "--session", session)

    def fetch_vault(
        self,
        session: str,
        *,
        trash: bool = False,
        include_status: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], VaultStatus | None]:
        """Fetch items + folders (and optionally status) in parallel.

        Every ``bw`` invocation starts a Node process, so running the reads
        concurrently cuts a refresh from the sum of their runtimes down to
        roughly the slowest single call.  ``bw sync`` is deliberately *not*
        run here; callers decide when to sync.
        """
        was_ipv4 = self.forced_ipv4
        with ThreadPoolExecutor(
            max_workers=3 if include_status else 2,
            thread_name_prefix="bw-fetch",
        ) as pool:
            status_future = pool.submit(self.status) if include_status else None
            items_future = pool.submit(self.list_items, session, trash=trash)
            folders_future = pool.submit(self.list_folders, session)

            error: BaseException | None = None
            status: VaultStatus | None = None
            raw_items: list[dict[str, Any]] = []
            raw_folders: list[dict[str, Any]] = []

            if status_future is not None:
                try:
                    status = status_future.result()
                except BaseException as exc:  # noqa: BLE001 - re-raised below
                    error = exc
            try:
                raw_items = items_future.result()
            except BaseException as exc:  # noqa: BLE001
                error = error or exc
            try:
                raw_folders = folders_future.result()
            except BaseException as exc:  # noqa: BLE001
                error = error or exc

        if error is not None:
            # If status just discovered a broken IPv6 route and switched bw to
            # IPv4-first, retry the reads once with the fixed environment.
            if (
                isinstance(error, BwNetworkError)
                and self.forced_ipv4
                and not was_ipv4
            ):
                return self.fetch_vault(
                    session, trash=trash, include_status=include_status
                )
            raise error
        return raw_items, raw_folders, status

    def fetch_vault_with_archive(
        self,
        session: str,
        *,
        include_status: bool = False,
    ) -> tuple[
        list[dict[str, Any]],
        list[dict[str, Any]],
        VaultStatus | None,
        list[dict[str, Any]],
        bool,
    ]:
        """Fetch active items, folders, optional status and archived items.

        All reads run concurrently.  Archived items are only returned when the
        account/CLI supports the archive feature; any error from the optional
        ``--archived`` read simply marks the archive as unavailable so
        non-premium users and older CLIs still load normally.
        """
        was_ipv4 = self.forced_ipv4
        workers = 3 + (1 if include_status else 0)
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="bw-fetch"
        ) as pool:
            status_future = pool.submit(self.status) if include_status else None
            items_future = pool.submit(self.list_items, session)
            folders_future = pool.submit(self.list_folders, session)
            archive_future = pool.submit(self.list_items, session, archived=True)

            error: BaseException | None = None
            status: VaultStatus | None = None
            raw_items: list[dict[str, Any]] = []
            raw_folders: list[dict[str, Any]] = []

            if status_future is not None:
                try:
                    status = status_future.result()
                except BaseException as exc:  # noqa: BLE001 - re-raised below
                    error = exc
            try:
                raw_items = items_future.result()
            except BaseException as exc:  # noqa: BLE001
                error = error or exc
            try:
                raw_folders = folders_future.result()
            except BaseException as exc:  # noqa: BLE001
                error = error or exc

            raw_archive: list[dict[str, Any]] = []
            archive_ok = False
            try:
                archived_raw = archive_future.result()
            except BaseException:  # noqa: BLE001 - optional feature
                archived_raw = []
            else:
                archive_ok = True
                raw_archive = [
                    raw
                    for raw in archived_raw
                    if isinstance(raw, dict) and raw.get("archivedDate")
                ]

        if error is not None:
            if (
                isinstance(error, BwNetworkError)
                and self.forced_ipv4
                and not was_ipv4
            ):
                return self.fetch_vault_with_archive(
                    session, include_status=include_status
                )
            raise error
        return raw_items, raw_folders, status, raw_archive, archive_ok

    @staticmethod
    def session_from_env() -> str:
        for name in ("BEAW_SESSION", "BW_SESSION"):
            value = os.environ.get(name, "").strip()
            if value:
                return value
        return ""


_SERVE_SESSION = "serve"


class ServeClient(BwClient):
    """Alternative backend that talks to ``bw serve`` over local HTTP.

    ``bw serve`` keeps a single Node process alive, so every request avoids
    spawning a new CLI process.  When no server is listening at *url* and
    *autostart* is true, a private ``bw serve`` process is started and
    terminated when Python exits.
    """

    status_is_fast = True

    def __init__(
        self,
        url: str | None = None,
        *,
        bw_bin: str | None = None,
        timeout: float = 30.0,
        autostart: bool = True,
    ) -> None:
        raw_url = (url or os.environ.get("BEAW_SERVE_URL") or "http://127.0.0.1:8087").strip()
        parsed = urllib.parse.urlparse(raw_url)
        if not parsed.scheme:
            parsed = urllib.parse.urlparse("http://" + raw_url)
        host = parsed.hostname or "127.0.0.1"
        if host == "localhost":
            host = "127.0.0.1"
        port = parsed.port or 8087
        self.base_url = f"{parsed.scheme or 'http'}://{host}:{port}"
        self.bw_bin = bw_bin or os.environ.get("BEAW_BW_BIN") or shutil.which("bw") or ""
        self.timeout = timeout
        self.autostart = autostart
        self.forced_ipv4 = False
        self.dns_mode = "system"
        self._proc: subprocess.Popen | None = None
        self._closed = False
        self._start_lock = threading.Lock()
        atexit.register(self.close)

    # ----------------------------------------------------------- lifecycle
    @staticmethod
    def _terminate_proc(proc: subprocess.Popen | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001 - best effort shutdown
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _start_server(self) -> bool:
        with self._start_lock:
            if not self.autostart or not self.bw_bin:
                return self._proc is not None
            if self._proc is not None:
                if self._proc.poll() is None:
                    return True
                self._proc = None
            parsed = urllib.parse.urlparse(self.base_url)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 8087
            argv = [self.bw_bin, "serve", "--hostname", host, "--port", str(port)]
            env = dict(os.environ)
            env.setdefault("BW_NOINTERACTION", "true")
            try:
                self._proc = subprocess.Popen(  # noqa: S603
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )
            except OSError:
                self._proc = None
                return False
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    self._proc = None
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    self._http(
                        "GET",
                        "/status",
                        retry=False,
                        timeout=min(1.0, max(0.05, remaining)),
                    )
                    return True
                except BwError:
                    time.sleep(0.12)
            # Timed out waiting for readiness: do not leave an orphaned private
            # server behind (and do not pretend it is healthy on the next call).
            self._terminate_proc(self._proc)
            self._proc = None
            return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        self._proc = None
        self._terminate_proc(proc)

    # -------------------------------------------------------------- http
    @staticmethod
    def _raise_serve_error(message: str) -> None:
        text = message or "bw serve request failed"
        low = text.lower()
        if "vault is locked" in low or "locked" in low:
            raise BwLocked(text)
        if "not logged in" in low or "unauthenticated" in low:
            raise BwUnauthenticated(text)
        if is_network_error(text):
            raise BwNetworkError(text)
        raise BwError(text)

    def _http(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        retry: bool = True,
        timeout: float | None = None,
    ) -> Any:
        query = {k: v for k, v in (params or {}).items() if v is not None}
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(
                request, timeout=self.timeout if timeout is None else timeout
            ) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {}
            message = (
                payload.get("message")
                if isinstance(payload, dict)
                else ""
            ) or f"bw serve {method} {path} failed ({exc.code})"
            self._raise_serve_error(str(message))
            raise BwError(str(message))  # pragma: no cover - _raise always raises
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if retry and self._start_server():
                return self._http(
                    method, path, params=params, body=body, retry=False
                )
            reason = getattr(exc, "reason", exc)
            raise BwNetworkError(f"cannot reach bw serve at {self.base_url}: {reason}") from exc
        try:
            payload = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise BwError("bw serve returned invalid JSON") from exc
        if isinstance(payload, dict) and payload.get("success") is False:
            self._raise_serve_error(str(payload.get("message") or "request failed"))
        if isinstance(payload, dict) and "success" in payload:
            return payload.get("data")
        return payload

    @staticmethod
    def _params(session: str = "", **extra: Any) -> dict[str, Any]:
        params = dict(extra)
        if session and session != _SERVE_SESSION:
            params["session"] = session
        return params

    # --------------------------------------------------------- public API
    def status(self) -> VaultStatus:
        data = self._http("GET", "/status")
        if isinstance(data, dict) and isinstance(data.get("template"), dict):
            raw = data["template"]
        elif isinstance(data, dict) and isinstance(data.get("data"), dict):
            raw = data["data"]
        elif isinstance(data, dict):
            raw = data
        else:
            raw = {}
        return VaultStatus(
            state=str(raw.get("status", "unknown")),
            server_url=str(raw.get("serverUrl", "")),
            email=str(raw.get("userEmail", "")),
            user_id=str(raw.get("userId", "")),
            last_sync=str(raw.get("lastSync", "")),
        )

    def quick_state(self) -> str:
        try:
            return self.status().state
        except BwError:
            return ""

    def quick_email(self) -> str:
        return ""

    def unlock(self, password: str) -> str:
        try:
            data = self._http("POST", "/unlock", body={"password": password})
        except BwError as exc:
            low = str(exc).lower()
            if any(
                marker in low
                for marker in (
                    "decryption operation failed",
                    "not the expected type",
                    "invalid master password",
                    "incorrect master password",
                )
            ):
                raise BwError("Invalid master password. Please try again.") from exc
            raise
        if isinstance(data, str) and data.strip():
            return data.strip()
        if isinstance(data, dict):
            for key in ("session", "sessionKey", "key", "raw"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return _SERVE_SESSION

    def list_items(
        self,
        session: str,
        *,
        trash: bool = False,
        archived: bool = False,
    ) -> list[dict[str, Any]]:
        params = self._params(session)
        if trash:
            params["trash"] = "true"
        if archived:
            params["archived"] = "true"
        data = self._http("GET", "/list/object/items", params=params)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return data["data"]
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        raise BwError("bw serve returned an unexpected items payload")

    def list_folders(self, session: str) -> list[dict[str, Any]]:
        data = self._http(
            "GET", "/list/object/folders", params=self._params(session)
        )
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return data["data"]
        return []

    def sync(self, session: str) -> None:
        self._http("POST", "/sync", params=self._params(session))

    def lock(self) -> None:
        self._http("POST", "/lock")

    def get_item(self, item_id: str, session: str) -> dict[str, Any]:
        data = self._http(
            "GET",
            f"/object/item/{urllib.parse.quote(item_id, safe='')}",
            params=self._params(session),
        )
        if isinstance(data, dict):
            return data
        raise BwError("bw serve returned an unexpected item payload")

    def create_item(self, raw: dict[str, Any], session: str) -> dict[str, Any]:
        data = self._http(
            "POST", "/object/item", params=self._params(session), body=raw
        )
        return data if isinstance(data, dict) else raw

    def edit_item(
        self, item_id: str, raw: dict[str, Any], session: str
    ) -> dict[str, Any]:
        data = self._http(
            "PUT",
            f"/object/item/{urllib.parse.quote(item_id, safe='')}",
            params=self._params(session),
            body=raw,
        )
        return data if isinstance(data, dict) else raw

    def delete_item(
        self, item_id: str, session: str, *, permanent: bool = False
    ) -> None:
        params = self._params(session)
        if permanent:
            params["permanent"] = "true"
        self._http(
            "DELETE",
            f"/object/item/{urllib.parse.quote(item_id, safe='')}",
            params=params,
        )

    def restore_item(self, item_id: str, session: str) -> None:
        self._http(
            "POST",
            f"/restore/item/{urllib.parse.quote(item_id, safe='')}",
            params=self._params(session),
        )

    def archive_item(self, item_id: str, session: str) -> None:
        path = f"/archive/item/{urllib.parse.quote(item_id, safe='')}"
        try:
            self._http("POST", path, params=self._params(session))
        except BwError as exc:
            low = str(exc).lower()
            # tolerate bw serve versions that expose archive via PUT only
            if "(404)" in low or "(405)" in low:
                try:
                    self._http("PUT", path, params=self._params(session))
                    return
                except BwError as retry_exc:
                    translated = _translate_archive_error(retry_exc, serve=True)
                    if translated is not retry_exc:
                        raise translated from retry_exc
                    raise
            translated = _translate_archive_error(exc, serve=True)
            if translated is not exc:
                raise translated from exc
            raise

    def unarchive_item(self, item_id: str, session: str) -> None:
        encoded = urllib.parse.quote(item_id, safe="")
        last_exc: BwError | None = None
        for path in (
            f"/restore/item/{encoded}",
            f"/unarchive/item/{encoded}",
            f"/archive/item/{encoded}",
        ):
            try:
                self._http("POST", path, params=self._params(session))
                return
            except BwError as exc:
                last_exc = exc
                low = str(exc).lower()
                if "(404)" not in low and "(405)" not in low:
                    raise
        if last_exc is not None:
            translated = _translate_archive_error(last_exc, serve=True)
            if translated is not last_exc:
                raise translated from last_exc
            raise last_exc

    def create_folder(self, name: str, session: str) -> dict[str, Any]:
        data = self._http(
            "POST",
            "/object/folder",
            params=self._params(session),
            body={"name": name},
        )
        return data if isinstance(data, dict) else {"name": name}

    def delete_folder(self, folder_id: str, session: str) -> None:
        self._http(
            "DELETE",
            f"/object/folder/{urllib.parse.quote(folder_id, safe='')}",
            params=self._params(session),
        )


def make_client(
    backend: str = "cli",
    *,
    bw_bin: str | None = None,
    serve_url: str | None = None,
) -> BwClient:
    """Create the configured vault backend (``cli`` or ``serve``)."""
    if (backend or "cli").strip().lower() == "serve":
        return ServeClient(serve_url, bw_bin=bw_bin)
    return BwClient(bw_bin)
