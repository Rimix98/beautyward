"""Minimal RFC 6238 / RFC 4226 TOTP helper so ``beaw`` can show live 2FA codes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import struct
import time
from urllib.parse import parse_qs, unquote, urlparse

from ._native import core as _core

__all__ = ["parse_otpauth", "totp", "seconds_left"]

_ALGOS = {
    "SHA1": hashlib.sha1,
    "SHA256": hashlib.sha256,
    "SHA512": hashlib.sha512,
}


def _b32decode(secret: str) -> bytes:
    secret = secret.strip().replace(" ", "").upper()
    secret += "=" * (-len(secret) % 8)
    return base64.b32decode(secret)


def _int_param(query: dict[str, list[str]], name: str, default: int) -> int | None:
    raw = (query.get(name) or [str(default)])[0].strip()
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def parse_otpauth(uri: str) -> dict | None:
    """Parse an ``otpauth://totp/...`` uri into its parameters.

    Returns ``None`` for anything that is not a usable TOTP URI (including
    invalid ``digits`` / ``period`` parameters) so callers never divide by
    zero or raise while rendering an item.
    """
    if not isinstance(uri, str) or not uri.startswith("otpauth://"):
        return None
    parsed = urlparse(uri)
    if parsed.netloc not in ("totp", "hotp"):
        # some clients put the type in the path
        if not parsed.path.startswith("/totp") and not parsed.path.startswith("totp"):
            return None
    query = parse_qs(parsed.query)
    secret = (query.get("secret") or [""])[0].strip()
    if not secret:
        return None
    digits = _int_param(query, "digits", 6)
    period = _int_param(query, "period", 30)
    if digits is None or not 1 <= digits <= 12:
        return None
    if period is None or period <= 0:
        return None
    return {
        "secret": unquote(secret),
        "digits": digits,
        "period": period,
        "algorithm": ((query.get("algorithm") or ["SHA1"])[0].strip() or "SHA1").upper(),
        "issuer": (query.get("issuer") or [""])[0],
        "account": unquote(parsed.path.rsplit("/", 1)[-1]) if parsed.path else "",
    }


def totp(uri: str, now: float | None = None) -> str | None:
    """Return the current 6-digit code for an otpauth uri (or None)."""
    params = parse_otpauth(uri)
    if params is None:
        return None
    return generate(
        params["secret"],
        digits=params["digits"],
        period=params["period"],
        algorithm=params["algorithm"],
        now=now,
    )


def generate(
    secret: str,
    *,
    digits: int = 6,
    period: int = 30,
    algorithm: str = "SHA1",
    now: float | None = None,
) -> str | None:
    """Return the TOTP code for *secret* or ``None`` for invalid input.

    Malformed secrets, parameters and timestamps never raise: the UI can call
    this on whatever an item stores and simply show "invalid otpauth uri".
    """
    current = time.time() if now is None else now
    if not isinstance(secret, str) or not isinstance(algorithm, str):
        return None
    if not isinstance(digits, int) or isinstance(digits, bool) or not 1 <= digits <= 12:
        return None
    if not isinstance(period, int) or isinstance(period, bool) or period <= 0:
        return None
    if (
        not isinstance(current, (int, float))
        or isinstance(current, bool)
    ):
        return None
    if isinstance(current, float) and not math.isfinite(current):
        return None
    try:
        counter = int(current // period)
    except (OverflowError, ValueError):
        return None
    if counter < 0 or counter >= 1 << 64:
        return None

    if (
        _core is not None
        and secret.isascii()
        and period <= 2**63 - 1
        and algorithm.isascii()
        and abs(current) <= 1e12
    ):
        try:
            code = _core.generate_totp(
                secret, digits, period, algorithm, float(current)
            )
        except Exception:  # noqa: BLE001 - fall through to pure Python
            code = None
        if code is not None:
            return code
    try:
        key = _b32decode(secret)
    except Exception:
        return None
    digestmod = _ALGOS.get(algorithm.upper(), hashlib.sha1)
    mac = hmac.new(key, struct.pack(">Q", counter), digestmod).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def seconds_left(period: int = 30, now: float | None = None) -> int:
    if not isinstance(period, (int, float)) or isinstance(period, bool) or period <= 0:
        return 0
    current = time.time() if now is None else now
    if (
        not isinstance(current, (int, float))
        or isinstance(current, bool)
        or (isinstance(current, float) and not math.isfinite(current))
    ):
        return 0
    return int(period - int(current % period))
