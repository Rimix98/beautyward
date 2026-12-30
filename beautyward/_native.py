"""Load the optional Rust extension (``beautyward._core``).

The extension is purely an accelerator: every call site keeps a pure-Python
fallback so the project still runs from a source checkout without cargo.
"""

from __future__ import annotations

import os

# Allow forcing the pure-Python path for debugging or A/B benchmarks:
#   BEAW_NATIVE=0 beaw --demo
_DISABLED = os.environ.get("BEAW_NATIVE", "1").strip().lower() in {
    "0",
    "false",
    "no",
    "off",
}

if _DISABLED:
    core = None
else:
    try:  # pragma: no cover - trivial import path, exercised when built
        from . import _core as core
    except Exception:  # noqa: BLE001 - missing/broken binary -> Python fallback
        core = None

__all__ = ["core", "available"]


def available() -> bool:
    return core is not None
