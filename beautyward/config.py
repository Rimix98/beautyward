"""Optional configuration file for beautyWard.

Settings are read from ``$BEAW_CONFIG`` or
``$XDG_CONFIG_HOME/beautyward/config.toml`` (``~/.config/beautyward/config.toml``)
and can be overridden through environment variables.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:  # Python >= 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

__all__ = ["Config", "config_path", "load_config"]

THEMES = ("tokyo-night", "high-contrast", "colorblind")
PREVIEW_MODES = ("auto", "on", "off")
BACKENDS = ("cli", "serve")


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _float(value: Any, default: float) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


@dataclass(slots=True)
class Config:
    sync_interval: float = 30.0
    auto_lock_minutes: float = 15.0
    clipboard_clear_seconds: float = 20.0
    preview: str = "auto"  # auto | on | off
    theme: str = "tokyo-night"  # tokyo-night | high-contrast | colorblind
    ascii_glyphs: bool = False
    readonly: bool = False
    backend: str = "cli"  # cli | serve
    serve_url: str = "http://127.0.0.1:8087"
    # optional key overrides: action name -> key
    keys: dict[str, str] = field(default_factory=dict)
    path: str = ""

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "Config":
        cfg = cls()
        section = data.get("general")
        if isinstance(section, dict):
            merged = dict(data)
            merged.pop("general", None)
            merged.update(section)
            data = merged

        if "sync_interval" in data:
            cfg.sync_interval = _float(data["sync_interval"], cfg.sync_interval)
        if "auto_lock_minutes" in data:
            cfg.auto_lock_minutes = _float(
                data["auto_lock_minutes"], cfg.auto_lock_minutes
            )
        if "clipboard_clear_seconds" in data:
            cfg.clipboard_clear_seconds = _float(
                data["clipboard_clear_seconds"], cfg.clipboard_clear_seconds
            )
        if "preview" in data:
            preview = str(data["preview"]).strip().lower()
            if preview in PREVIEW_MODES:
                cfg.preview = preview
        if "theme" in data:
            theme = str(data["theme"]).strip().lower()
            if theme in THEMES:
                cfg.theme = theme
        if "ascii" in data:
            cfg.ascii_glyphs = _bool(data["ascii"])
        if "ascii_glyphs" in data:
            cfg.ascii_glyphs = _bool(data["ascii_glyphs"])
        if "readonly" in data:
            cfg.readonly = _bool(data["readonly"])
        if "backend" in data:
            backend = str(data["backend"]).strip().lower()
            if backend in BACKENDS:
                cfg.backend = backend
        if "serve_url" in data:
            url = str(data["serve_url"]).strip()
            if url:
                cfg.serve_url = url
        keys = data.get("keys")
        if isinstance(keys, dict):
            cfg.keys = {
                str(k): str(v) for k, v in keys.items() if isinstance(k, str)
            }
        return cfg

    def apply_env(self, env: dict[str, str] | None = None) -> "Config":
        source = os.environ if env is None else env
        if "BEAW_SYNC_INTERVAL" in source:
            raw = source["BEAW_SYNC_INTERVAL"].strip().lower()
            if raw in ("off", "none", "false", "no"):
                self.sync_interval = 0.0
            else:
                self.sync_interval = _float(raw, self.sync_interval)
        if "BEAW_AUTO_LOCK_MINUTES" in source:
            self.auto_lock_minutes = _float(
                source["BEAW_AUTO_LOCK_MINUTES"], self.auto_lock_minutes
            )
        if "BEAW_CLIPBOARD_CLEAR" in source:
            self.clipboard_clear_seconds = _float(
                source["BEAW_CLIPBOARD_CLEAR"], self.clipboard_clear_seconds
            )
        if "BEAW_PREVIEW" in source:
            preview = source["BEAW_PREVIEW"].strip().lower()
            if preview in PREVIEW_MODES:
                self.preview = preview
        if "BEAW_THEME" in source:
            theme = source["BEAW_THEME"].strip().lower()
            if theme in THEMES:
                self.theme = theme
        if "BEAW_ASCII" in source:
            self.ascii_glyphs = _bool(source["BEAW_ASCII"])
        if "BEAW_READONLY" in source:
            self.readonly = _bool(source["BEAW_READONLY"])
        if "BEAW_BACKEND" in source:
            backend = source["BEAW_BACKEND"].strip().lower()
            if backend in BACKENDS:
                self.backend = backend
        if "BEAW_SERVE_URL" in source:
            url = source["BEAW_SERVE_URL"].strip()
            if url:
                self.serve_url = url
        return self


def config_path() -> Path:
    override = os.environ.get("BEAW_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "beautyward" / "config.toml"


def load_config(path: str | Path | None = None) -> Config:
    """Load config from *path* (or the default location) plus env overrides."""
    target = Path(path).expanduser() if path else config_path()
    data: dict[str, Any] = {}
    if target.is_file() and tomllib is not None:
        try:
            with target.open("rb") as handle:
                loaded = tomllib.load(handle)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    config = Config.from_mapping(data)
    config.path = str(target)
    config.apply_env()
    return config
