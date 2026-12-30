#!/usr/bin/env python3
"""Build the optional Rust acceleration extension in-place.

Run with:  .venv/bin/python scripts/build_rust.py

Produces ``beautyward/_core<EXT_SUFFIX>``.  beautyward works without it (pure
Python fallback), but uses the native module automatically when present.

By default Cargo is invoked with ``--offline`` so the build works with a
pre-populated crate cache.  Set ``BEAW_CARGO_OFFLINE=0`` to allow Cargo to
download missing crates.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import sysconfig

ROOT = pathlib.Path(__file__).resolve().parent.parent


def main() -> int:
    cargo = shutil.which("cargo") or str(pathlib.Path.home() / ".cargo/bin/cargo")
    if not pathlib.Path(cargo).exists():
        print(
            "cargo not found - install Rust to build the native extension "
            "(the pure-Python fallback still works)",
            file=sys.stderr,
        )
        return 1
    manifest = ROOT / "rust_core" / "Cargo.toml"
    env = dict(os.environ)
    # use the same Python headers / interpreter as the running virtualenv
    env.setdefault("PYO3_PYTHON", sys.executable)
    args = [cargo, "build", "--release", "--manifest-path", str(manifest)]
    offline = os.environ.get("BEAW_CARGO_OFFLINE", "1") == "1"
    if offline:
        args.append("--offline")
    try:
        subprocess.run(args, check=True, cwd=ROOT, env=env)
    except subprocess.CalledProcessError as exc:
        if offline:
            print(
                "cargo build failed offline; retry with BEAW_CARGO_OFFLINE=0 "
                "if the crates need to be downloaded",
                file=sys.stderr,
            )
        return exc.returncode or 1

    suffix = sysconfig.get_config_var("EXT_SUFFIX") or ".so"
    target = ROOT / "beautyward" / f"_core{suffix}"
    release = ROOT / "rust_core" / "target" / "release"
    candidates = [
        release / "lib_core.so",
        release / "lib_core.dylib",
        release / "_core.dll",
        release / "core.dll",
    ]
    built = next((path for path in candidates if path.exists()), None)
    if built is None:
        print(
            f"built library not found under {release} "
            f"(looked for {', '.join(p.name for p in candidates)})",
            file=sys.stderr,
        )
        return 1
    shutil.copy2(built, target)
    print(f"built {target.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
