"""Tests for the optional Rust extension and its pure-Python fallbacks.

Run with:  .venv/bin/python tests/native.py
Optional benchmark:  .venv/bin/python tests/native.py --bench

Every accelerated call site is compared against the pure-Python path; if the
extension has not been built (or ``BEAW_NATIVE=0`` is set) the parity checks
still exercise the fallback and the suite passes.
"""

from __future__ import annotations

import base64
import gc
import importlib
import importlib.util
import math
import os
import random
import string
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from beautyward import _native, generator, health, search, totp
from beautyward.demo import demo_folders, demo_items
from beautyward.models import parse_folders, parse_items

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


@contextmanager
def patched_core(module, value):
    original = module._core
    module._core = value
    try:
        yield
    finally:
        module._core = original


def outcome(fn, *args, **kwargs):
    try:
        return ("ok", fn(*args, **kwargs))
    except Exception as exc:  # noqa: BLE001 - test compares failure modes too
        return ("exc", type(exc).__name__)


def assert_parity(module, fn, *args, **kwargs):
    """Run *fn* with ``module._core`` disabled and enabled; assert equality."""
    with patched_core(module, None):
        fallback = outcome(fn, *args, **kwargs)
    current = outcome(fn, *args, **kwargs)
    assert current == fallback, (fn, args, kwargs, current, fallback)
    return current


def raw_login(
    item_id: str,
    *,
    password: str = "Zt8%nW3&Gy6^Bu1*",
    revision: str = "2024-01-01T00:00:00Z",
    totp: str = "JBSWY3DPEHPK3PXP",
    uris: tuple[str, ...] = ("https://example.com",),
    name: str = "Item",
) -> dict:
    return {
        "id": item_id,
        "type": 1,
        "name": name,
        "revisionDate": revision,
        "login": {
            "username": "user",
            "password": password,
            "totp": totp or None,
            "uris": [{"uri": uri} for uri in uris],
        },
        "fields": [],
        "notes": "",
    }


# ------------------------------------------------------------------- loading


def test_native_loading() -> None:
    import beautyward._native as native

    had_env = "BEAW_NATIVE" in os.environ
    old_env = os.environ.get("BEAW_NATIVE")
    initial_available = native.available()
    extension_present = importlib.util.find_spec("beautyward._core") is not None

    try:
        for disabled in ("0", "false", "no", "off", " OFF "):
            os.environ["BEAW_NATIVE"] = disabled
            reloaded = importlib.reload(native)
            assert reloaded.core is None, disabled
            assert not reloaded.available(), disabled

        os.environ["BEAW_NATIVE"] = "1"
        reloaded = importlib.reload(native)
        assert reloaded.available() == extension_present
        assert reloaded.available() == (reloaded.core is not None)
    finally:
        if had_env:
            os.environ["BEAW_NATIVE"] = old_env  # type: ignore[assignment]
        else:
            os.environ.pop("BEAW_NATIVE", None)
        importlib.reload(native)

    assert native.available() == initial_available
    print(f"native loading OK ({'available' if initial_available else 'fallback'})")


# ---------------------------------------------------------------------- TOTP


def test_totp() -> None:
    # RFC 6238 vectors (8 digits) at two timestamps.
    secret_bytes = {
        "SHA1": b"12345678901234567890",
        "SHA256": b"12345678901234567890123456789012",
        "SHA512": b"1234567890123456789012345678901234567890123456789012345678901234",
    }
    vectors = {
        59: {"SHA1": "94287082", "SHA256": "46119246", "SHA512": "90693936"},
        1111111109: {"SHA1": "07081804", "SHA256": "68084774", "SHA512": "25091201"},
    }
    for algorithm, raw in secret_bytes.items():
        secret = base64.b32encode(raw).decode("ascii")
        for timestamp, expected in vectors.items():
            code = assert_parity(
                totp,
                totp.generate,
                secret,
                digits=8,
                algorithm=algorithm,
                now=timestamp,
            )
            assert code == ("ok", expected[algorithm]), (algorithm, timestamp, code)

    rfc_secret = base64.b32encode(secret_bytes["SHA1"]).decode("ascii")
    uri = f"otpauth://totp/Example:me?secret={rfc_secret}&digits=6"
    assert assert_parity(totp, totp.totp, uri, now=59) == ("ok", "287082")

    # Inputs that must stay compatible with the Python fallback.
    edge_cases = [
        ("", {}),
        ("A", {}),
        ("AA", {}),
        ("MZXW6", {"now": 59}),
        ("MZXW6===", {"now": 59}),
        ("MZXW6====", {"now": 59}),
        ("JBSW Y3DP EHPK 3PXP", {"now": 59}),
        ("\x1cJBSWY3DPEHPK3PXP\t\n", {"now": 59}),
        ("jbswy3dpehpk3pxp", {"now": 59}),
        ("JBSWY3DPEHPK3PXP", {"algorithm": "sha256", "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"algorithm": "unknown", "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"algorithm": None, "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"algorithm": "SHA-256", "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"digits": True, "period": True, "now": True}),
        ("JBSWY3DPEHPK3PXP", {"digits": 1, "period": 1, "now": 1}),
        ("JBSWY3DPEHPK3PXP", {"digits": 12, "period": 60, "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"digits": 0, "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"digits": 13, "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"period": 0, "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"period": -30, "now": 59}),
        ("JBSWY3DPEHPK3PXP", {"now": 0}),
        ("JBSWY3DPEHPK3PXP", {"now": 29.999}),
        ("JBSWY3DPEHPK3PXP", {"now": 1700000000.5}),
        ("JBSWY3DPEHPK3PXP", {"now": -1}),
        ("JBSWY3DPEHPK3PXP", {"now": 10**20}),
        ("JBSWY3DPEHPK3PXP", {"now": float("nan")}),
        ("JBSWY3DPEHPK3PXP", {"now": float("inf")}),
        ("JBSWY3DPEHPK3PXP", {"now": "59"}),
        ("éééééééé", {"now": 59}),
    ]
    for secret, kwargs in edge_cases:
        assert_parity(totp, totp.generate, secret, **kwargs)
    print("TOTP parity OK")


# ----------------------------------------------------------------- generator


def test_generator_strength() -> None:
    assert assert_parity(generator, generator.password_strength, "") == (
        "ok",
        (0, "empty", 0.0),
    )
    strength_pw = "Zt8%nW3&Gy6^Bu1*"
    score, label, entropy = generator.password_strength(strength_pw)
    assert (score, label) == (4, "excellent")
    assert math.isclose(entropy, len(strength_pw) * math.log2(86))

    cases = ["a", "A", "1", "!", " ", "\n", "\x00", "\x7f", "abc", "abcdefgh", "123456"]
    for ch in map(chr, range(128)):
        cases.extend([ch, ch * 8, "Aa1!" + ch])
    rng = random.Random(20261228)
    for _ in range(300):
        length = rng.randrange(0, 40)
        cases.append("".join(chr(rng.randrange(32, 127)) for _ in range(length)))
    for length in range(0, 64):
        for pool in ("a", "A", "1", "!", "aA", "a1", "aA1", "aA1?", " ", "\x1c"):
            cases.append((pool * ((length // len(pool)) + 1))[:length])
    cases.extend(["é", "Пароль123!", None, 123, b"abc"])
    for password in cases:
        assert_parity(generator, generator.password_strength, password)
    print("generator strength parity OK")


# -------------------------------------------------------------------- health


def health_signature(report: health.HealthReport) -> tuple:
    id_map = report.id_map()
    return (
        [item.id for item in report.items],
        [
            (group.password, [item.id for item in group.items])
            for group in report.reused_groups
        ],
        [(entry.item.id, entry.reason) for entry in report.weak],
        [item.id for item in report.old],
        [item.id for item in report.missing_2fa],
        [(entry.item.id, entry.uri) for entry in report.insecure],
        [item.id for item in report.no_password],
        report.score,
        report.score_label,
        {key: sorted(id_map[key]) for key in sorted(id_map)},
    )


def test_password_weakness() -> None:
    samples = [
        "",
        "a",
        "abcdefg",
        "abcdefgh",
        "abcdefghijk",
        "abcdefghijkl",
        "qwertyui",
        "PASSWORD1234",
        "my-password-2026",
        "49381726354012",
        "aaaaaaaaaaaaaa",
        "aaaaaaaaaaab",
        "mnbvcxz456789",
        "Zt8%nW3&Gy6^Bu1*",
        "é",
        "Пароль123!",
        None,
        123,
    ]
    rng = random.Random(42)
    for _ in range(200):
        length = rng.randrange(0, 25)
        samples.append("".join(chr(rng.randrange(32, 127)) for _ in range(length)))
    for password in samples:
        assert_parity(health, health.password_weakness, password)
    assert assert_parity(health, health.password_weakness, "abc") == (
        "ok",
        "very short (3 chars)",
    )
    assert assert_parity(health, health.password_weakness, "qwertyuiopas") == (
        "ok",
        "common password pattern",
    )
    assert assert_parity(health, health.password_weakness, "49381726354012") == (
        "ok",
        "digits only",
    )
    print("health weakness parity OK")


def test_health_analysis() -> None:
    items = parse_items(demo_items(), parse_folders(demo_folders()))
    analysis = lambda **kw: health_signature(health.analyze(items, **kw))  # noqa: E731
    assert assert_parity(health, analysis, now=NOW, old_days=health.OLD_DAYS)[0] == "ok"

    # Exact/sub-microsecond timestamp boundary (regression: float seconds).
    for micro in (0, 1, 123456, 500000, 999999):
        now = datetime(2026, 6, 15, 12, 34, 56, micro, tzinfo=timezone.utc)
        for delta_us, expected in ((0, True), (1, False)):
            revision = (
                now - timedelta(days=365) + timedelta(microseconds=delta_us)
            ).isoformat().replace("+00:00", "Z")
            boundary_items = parse_items([raw_login("b", revision=revision)])
            result = assert_parity(
                health,
                lambda: bool(health.analyze(boundary_items, now=now).old),
            )
            assert result == ("ok", expected), (micro, delta_us, result)

    # Timestamp parsing parity across ISO variants and invalid values.
    revisions = [
        "2024-01-01T00:00:00Z",
        "2024-01-01T00:00:00.123456789Z",
        "2024-01-01 00:00:00+00:00",
        "2024-01-01T00:00:00+02:00",
        "2024-01-01T00:00:00+0200",
        "2024-01-01T00:00:00+02",
        "2024-01-01T00:00:00+02:00:30",
        "2024-01-01T00:00:00+02:00:00.5",
        "2024-01-01T00:00:00Z:00",
        "2024-01-01T00:00:00+02:00Z",
        "2024-01-01T00:00:00z",
        "2024-01-01T24:00:00",
        "2024-01-01",
        "20240101",
        "2024-W01-1",
        "2024-01-01Z",
        "2024-01-01ZZ",
        "2024-01-01Z+02:00",
        "2024-01-01+02:00",
        "not a date",
        "2024-02-30T00:00:00Z",
        "2024-13-01T00:00:00Z",
        "2024-01-01T00:00:00+24:00",
    ]
    format_items = parse_items(
        [raw_login(str(i), revision=rev) for i, rev in enumerate(revisions)]
    )
    format_analysis = lambda **kw: health_signature(  # noqa: E731
        health.analyze(format_items, **kw)
    )
    for now in (datetime(2024, 6, 1, tzinfo=timezone.utc), datetime(2024, 6, 1)):
        for old_days in (0, 365, -1, True, 365.5, "365", None):
            assert_parity(
                health, format_analysis, now=now, old_days=old_days
            )

    # ASCII-only control separators exercise the native URI check.
    control_items = parse_items(
        [
            raw_login("c1", uris=("\x1chttp://leading.example",)),
            raw_login("c2", uris=(" \t HTTP://UPPER.example",)),
            raw_login("c3", password="", uris=("http://nopass.example",)),
        ]
    )
    control_sig = assert_parity(
        health,
        lambda: health_signature(health.analyze(control_items, now=NOW)),
    )
    assert control_sig[0] == "ok"
    assert {entry[0] for entry in control_sig[1][5]} == {"c1", "c2", "c3"}

    # Non-ASCII passwords/URIs fall back to the Python implementation.
    mixed_items = parse_items(
        [
            raw_login("u1", password="Пароль123!", uris=("http://example.com",)),
            raw_login("u2", uris=("http://é.example",)),
            raw_login("u3", uris=("https://İ.example",)),
        ]
    )
    mixed_analysis = lambda **kw: health_signature(  # noqa: E731
        health.analyze(mixed_items, **kw)
    )
    assert_parity(health, mixed_analysis, now=NOW, old_days=365)
    print("health analysis parity OK")


# -------------------------------------------------------------------- search


def test_search() -> None:
    items = parse_items(demo_items(), parse_folders(demo_folders()))
    report = health.analyze(items, now=NOW)
    health_ids = report.id_map()

    queries = [
        "",
        "git",
        "~gthb",
        "type:login",
        "type:note",
        "type:card",
        "is:favorite",
        "is:reused",
        "is:weak",
        "is:old",
        "is:http",
        "is:archived",
        "is:deleted",
        "has:totp type:login",
        "has:history",
        "has:fields has:attachments",
        "-user:family",
        "folder:work url:github",
        "name:git folder:work",
        "notes:printed",
        "url:steam",
        "~nflx",
        "-type:login -has:url",
        "folder:Work",
        "   ",
        "is:weak is:old",
        "is:favorite -type:note",
        'name:"DB staging"',
        "~db st",
        # free-text negation / multi-term / quoted palette queries
        "-bank",
        "-family",
        "git work",
        "~gthb",
        "is:weak -home",
        '"recovery codes"',
    ]

    def search_ids(text, hid=None):
        return [item.id for item in search.search_items(items, text, hid)]

    def rank_ids(text, hid=None):
        return [item.id for item in search.rank_items(items, text, hid)]

    for query in queries:
        assert_parity(search, search_ids, query, health_ids)
        assert_parity(search, rank_ids, query, health_ids)

    # Direct SearchIndex usage matches the pure-Python matcher/ranker.
    index = search.build_index(items, health_ids)
    if index is not None:
        for query in queries:
            parsed = search.parse_query(query)
            native_ids = [
                item.id for item in search.filter_items(index, items, parsed)
            ]
            with patched_core(search, None):
                python_ids = [
                    item.id for item in items if parsed.matches(item, health_ids)
                ]
            assert native_ids == python_ids, query

            native_rank = [
                item.id for item in search.rank_with_index(index, items, query)
            ]
            with patched_core(search, None):
                python_rank = [
                    item.id for item in search.rank_items(items, query, health_ids)
                ]
            assert native_rank == python_rank, query

    # Fuzzy helpers over ASCII + Unicode inputs.
    rng = random.Random(9)
    alphabet = string.ascii_letters + string.digits + " -_/éß♥"
    for _ in range(300):
        needle = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 8)))
        haystack = "".join(
            rng.choice(alphabet) for _ in range(rng.randrange(0, 24))
        )
        assert_parity(search, search.fuzzy_subsequence, needle, haystack)
        assert_parity(search, search.fuzzy_match, needle, haystack)
    print("search parity OK")


def test_search_cache_invalidation() -> None:
    items = parse_items(demo_items(), parse_folders(demo_folders()))
    health_ids = {
        "reused": set(),
        "weak": set(),
        "old": set(),
        "no2fa": set(),
        "http": set(),
    }
    search._INDEX_CACHE.clear()

    # In-place health-set mutation must not keep a stale index.
    target = items[0]
    assert search.search_items(items, "is:weak", health_ids) == []
    health_ids["weak"].add(target.id)
    found = search.search_items(items, "is:weak", health_ids)
    assert [item.id for item in found] == [target.id]
    health_ids["weak"].clear()
    assert search.search_items(items, "is:weak", health_ids) == []

    # Item.reindex() invalidates cached search data and the cached tuple.
    query = "folder:zzz-native-regression"
    assert search.search_items(items, query, health_ids) == []
    old_folder = target.folder
    old_fields = target.native_fields()
    old_health = target.native_health_fields()
    assert target.native_fields() is old_fields
    target.folder = "zzz-native-regression"
    target.uris = target.uris + ["http://changed.example"]
    target.reindex()
    new_fields = target.native_fields()
    new_health = target.native_health_fields()
    assert new_fields is not old_fields
    assert new_health is not old_health
    assert "zzz-native-regression" in new_fields[4]
    assert search.search_items(items, query, health_ids) == [target]
    assert [item.id for item in found] == [target.id]
    target.folder = old_folder
    target.uris = target.uris[:-1]
    target.reindex()
    assert search.search_items(items, query, health_ids) == []

    # Standalone index cache is bounded and order-sensitive.
    for size in range(1, search._INDEX_CACHE_MAX + 4):
        search.search_items(items[:size], "a", health_ids)
    assert len(search._INDEX_CACHE) <= search._INDEX_CACHE_MAX
    reversed_items = list(reversed(items))
    result = search.search_items(reversed_items, "type:login", health_ids)
    assert [item.id for item in result] == [
        item.id for item in reversed_items if item.type.label == "login"
    ]
    search._INDEX_CACHE.clear()
    print("search cache invalidation OK")


# ----------------------------------------------------------------- benchmark


def run_benchmark() -> None:
    if not _native.available():
        print("benchmark skipped (native extension unavailable)")
        return

    raw = [
        {
            "id": f"id{i}",
            "type": 1,
            "name": f"Item {i} GitHub Bank Mail",
            "favorite": i % 7 == 0,
            "folderId": "f1",
            "notes": "some notes here backup",
            "revisionDate": "2026-01-01T00:00:00.000Z",
            "creationDate": "2025-01-01T00:00:00.000Z",
            "login": {
                "username": f"user{i}@example.com",
                "password": "Zt8%nW3&Gy6^Bu1*" if i % 11 else "password123",
                "totp": "otpauth://totp/X?secret=JBSWY3DPEHPK3PXP"
                if i % 3
                else None,
                "uris": [{"uri": f"https://service{i}.example.com"}],
            },
            "fields": [{"name": "x", "value": "y"}],
            "attachments": [],
            "collectionIds": ["c1"],
        }
        for i in range(5000)
    ]
    items = parse_items(raw, parse_folders([{"id": "f1", "name": "Work"}]))
    health_ids = health.analyze(items).id_map()

    def measure(label, fn, repeat=10):
        gc.collect()
        t0 = time.perf_counter()
        for _ in range(repeat):
            fn()
        return time.perf_counter() - t0

    for query in ("git", "type:login is:weak", "~itm", "name:github"):
        search.search_items(items, query, health_ids)
        native_t = measure(query, lambda q=query: search.search_items(items, q, health_ids), 50)
        with patched_core(search, None):
            python_t = measure(
                query, lambda q=query: search.search_items(items, q, health_ids), 50
            )
        print(
            f"search {query:20s} rust={native_t:.4f}s "
            f"python={python_t:.4f}s speedup={python_t / native_t:.1f}x"
        )

    health.analyze(items)
    native_t = measure("health", lambda: health.analyze(items), 20)
    with patched_core(health, None):
        python_t = measure("health", lambda: health.analyze(items), 20)
    print(
        f"health x20             rust={native_t:.4f}s "
        f"python={python_t:.4f}s speedup={python_t / native_t:.1f}x"
    )

    uri = "otpauth://totp/Example:me?secret=JBSWY3DPEHPK3PXP"
    native_t = measure("totp", lambda: totp.totp(uri, now=1700000000), 10000)
    with patched_core(totp, None):
        python_t = measure("totp", lambda: totp.totp(uri, now=1700000000), 10000)
    print(
        f"totp x10000            rust={native_t:.4f}s "
        f"python={python_t:.4f}s speedup={python_t / native_t:.1f}x"
    )

    password = "Zt8%nW3&Gy6^Bu1*"
    native_t = measure(
        "strength", lambda: generator.password_strength(password), 100000
    )
    with patched_core(generator, None):
        python_t = measure(
            "strength", lambda: generator.password_strength(password), 100000
        )
    print(
        f"strength x100000       rust={native_t:.4f}s "
        f"python={python_t:.4f}s speedup={python_t / native_t:.1f}x"
    )


def main() -> int:
    test_native_loading()
    test_totp()
    test_generator_strength()
    test_password_weakness()
    test_health_analysis()
    test_search()
    test_search_cache_invalidation()
    if "--bench" in sys.argv:
        run_benchmark()
    print("NATIVE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
