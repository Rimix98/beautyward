"""Command line entry point for ``beaw``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import __version__

BANNER = r"""
 ____                      _       _
| __ ) _ __ _____  ___   _(_) __ _| |
|  _ \| '__/ _ \ \/ / | | | |/ _` | |
| |_) | | |  __/>  <| |_| | | (_| | |
|____/|_|  \___/_/\_\\__,_|_|\__,_|_|
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="beaw",
        description="beautyWard - browse your Bitwarden vault in a TUI "
        "(wraps 'bw list items').",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  beaw                      unlock when asked, then list the vault\n"
            "  beaw --session $BW_SESSION  reuse an existing bw session key\n"
            "  beaw --demo               play with a built-in sample vault\n"
            "  beaw --check              print the bw vault status and exit\n"
            "  beaw --health             print a local vault health report and exit\n"
            "  beaw --health --json      same, machine readable (no secrets)\n"
            "  beaw --generate           generate a 20 character password\n"
            "  beaw --generate passphrase --words 6\n"
            "  beaw --theme colorblind --ascii --readonly\n"
        ),
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="browse a built-in sample vault (no bw needed)",
    )
    parser.add_argument(
        "--session",
        default="",
        metavar="KEY",
        help="bw session key; defaults to $BEAW_SESSION or $BW_SESSION",
    )
    parser.add_argument(
        "--bw-bin",
        default=None,
        metavar="PATH",
        help="path to the bw executable (default: look it up in $PATH)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="print the status reported by 'bw status' and exit",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"beautyWard {__version__}",
    )

    config = parser.add_argument_group("configuration")
    config.add_argument(
        "--config",
        default=None,
        metavar="PATH",
        help="config file (default: $BEAW_CONFIG or $XDG_CONFIG_HOME/beautyward/config.toml)",
    )
    config.add_argument(
        "--theme",
        choices=("tokyo-night", "high-contrast", "colorblind"),
        default=None,
        help="colour theme",
    )
    config.add_argument(
        "--ascii",
        dest="ascii_glyphs",
        action="store_true",
        default=None,
        help="use ASCII-only glyphs (for limited terminals/fonts)",
    )
    config.add_argument(
        "--no-ascii",
        dest="ascii_glyphs",
        action="store_false",
        help="force Unicode glyphs (overrides config/env)",
    )
    config.add_argument(
        "--readonly",
        action="store_true",
        default=None,
        help="disable add/edit/delete/restore in the TUI",
    )
    config.add_argument(
        "--preview",
        choices=("auto", "on", "off"),
        default=None,
        help="side preview pane (auto shows it on wide terminals)",
    )
    config.add_argument(
        "--backend",
        choices=("cli", "serve"),
        default=None,
        help="vault backend: 'cli' spawns bw per call, 'serve' uses local bw serve",
    )
    config.add_argument(
        "--serve-url",
        default=None,
        metavar="URL",
        help="base url of a running bw serve (default http://127.0.0.1:8087)",
    )
    config.add_argument(
        "--auto-lock",
        type=float,
        default=None,
        metavar="MINUTES",
        help="lock the vault after this many idle minutes (0 disables)",
    )
    config.add_argument(
        "--clipboard-clear",
        type=float,
        default=None,
        metavar="SECONDS",
        help="clear the clipboard after this many seconds (0 disables)",
    )
    config.add_argument(
        "--sync-interval",
        type=float,
        default=None,
        metavar="SECONDS",
        help="auto sync interval in seconds (0 disables)",
    )

    headless = parser.add_argument_group("headless tools")
    headless.add_argument(
        "--health",
        action="store_true",
        help="print a local vault health report and exit (no premium needed)",
    )
    headless.add_argument(
        "--json",
        action="store_true",
        help="with --health: print JSON instead of text (never includes passwords)",
    )
    headless.add_argument(
        "--generate",
        nargs="?",
        const="password",
        choices=("password", "passphrase"),
        default=None,
        metavar="{password,passphrase}",
        help="generate a password (default) or passphrase locally and exit",
    )
    headless.add_argument("--length", type=int, default=20, help="password length (default 20)")
    headless.add_argument("--words", type=int, default=5, help="passphrase word count (default 5)")
    headless.add_argument("--separator", default="-", help="passphrase separator (default '-')")
    headless.add_argument("--no-upper", action="store_true", help="password: no uppercase")
    headless.add_argument("--no-lower", action="store_true", help="password: no lowercase")
    headless.add_argument("--no-digits", action="store_true", help="password: no digits")
    headless.add_argument("--no-symbols", action="store_true", help="password: no symbols")
    headless.add_argument("--avoid-ambiguous", action="store_true", help="password: skip look-alike chars")
    headless.add_argument("--no-capitalize", action="store_true", help="passphrase: lowercase words")
    headless.add_argument("--no-number", action="store_true", help="passphrase: no trailing number")
    return parser


def _check(bw_bin: str | None) -> int:
    from .vault import BwClient, BwError

    try:
        client = BwClient(bw_bin)
        status = client.status()
    except BwError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"status:      {status.state}")
    print(f"account:     {status.email or '-'}")
    print(f"server:      {status.server_url or '-'}")
    print(f"last sync:   {status.last_sync or '-'}")
    return 0 if status.state == "unlocked" else 1


def _apply_cli_overrides(cfg: Any, args: argparse.Namespace) -> None:
    if args.theme is not None:
        cfg.theme = args.theme
    if args.ascii_glyphs is not None:
        cfg.ascii_glyphs = args.ascii_glyphs
    if args.readonly:
        cfg.readonly = True
    if args.preview is not None:
        cfg.preview = args.preview
    if args.backend is not None:
        cfg.backend = args.backend
    if args.serve_url is not None:
        cfg.serve_url = args.serve_url
    if args.auto_lock is not None:
        cfg.auto_lock_minutes = max(0.0, args.auto_lock)
    if args.clipboard_clear is not None:
        cfg.clipboard_clear_seconds = max(0.0, args.clipboard_clear)
    if args.sync_interval is not None:
        cfg.sync_interval = max(0.0, args.sync_interval)


def _load_vault_items(args: argparse.Namespace, cfg: Any):
    """Fetch raw items through the configured backend (headless)."""
    from .vault import BwClient, BwError, make_client

    client = make_client(
        cfg.backend, bw_bin=args.bw_bin, serve_url=cfg.serve_url
    )
    session = args.session or BwClient.session_from_env()
    if not session:
        password = (
            os.environ.get("BEAW_MASTER_PASSWORD")
            or os.environ.get("BW_MASTER_PASSWORD")
            or ""
        )
        if password:
            session = client.unlock(password)
        else:
            status = client.status()
            if status.state != "unlocked":
                raise BwError(
                    "vault is locked - pass --session or set BEAW_MASTER_PASSWORD"
                )
            session = ""
    raw_items = client.list_items(session)
    raw_folders = client.list_folders(session)
    status = client.status()
    return raw_items, raw_folders, status


def _health(args: argparse.Namespace, cfg: Any) -> int:
    from .health import analyze, format_report, report_to_dict
    from .models import parse_folders, parse_items
    from .vault import BwError, is_network_error

    if args.demo:
        from .demo import demo_folders, demo_items

        raw_items, raw_folders = demo_items(), demo_folders()
    else:
        try:
            raw_items, raw_folders, _status = _load_vault_items(args, cfg)
        except BwError as exc:
            message = str(exc)
            if is_network_error(message):
                message = "cannot reach the Bitwarden server"
            print(f"error: {message}", file=sys.stderr)
            return 2
        except Exception as exc:  # pragma: no cover - defensive
            print(f"error: {exc}", file=sys.stderr)
            return 2
    folders = parse_folders(raw_folders)
    items = parse_items(raw_items, folders)
    report = analyze(items)
    if args.json:
        print(json.dumps(report_to_dict(report), indent=2, ensure_ascii=False))
    else:
        print(format_report(report))
    return 0


def _generate(args: argparse.Namespace) -> int:
    from .generator import generate_passphrase, generate_password

    mode = args.generate or "password"
    try:
        if mode == "passphrase":
            value = generate_passphrase(
                words=args.words,
                separator=args.separator,
                capitalize=not args.no_capitalize,
                include_number=not args.no_number,
            )
        else:
            value = generate_password(
                length=args.length,
                uppercase=not args.no_upper,
                lowercase=not args.no_lower,
                digits=not args.no_digits,
                symbols=not args.no_symbols,
                avoid_ambiguous=args.avoid_ambiguous,
            )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(value)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from .config import load_config

    cfg = load_config(args.config)
    _apply_cli_overrides(cfg, args)

    if args.generate is not None:
        return _generate(args)
    if args.health:
        return _health(args, cfg)
    if args.check:
        return _check(args.bw_bin)

    from .app import BeautyWard
    from .vault import BwClient

    session = args.session or BwClient.session_from_env()
    app = BeautyWard(
        demo=args.demo,
        session=session,
        bw_bin=args.bw_bin,
        config=cfg,
    )
    app.run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
