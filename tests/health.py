"""Tests for the local vault health check and the repeated-password UI.

Run with:  .venv/bin/python tests/health.py
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from beautyward.health import analyze, password_weakness
from beautyward.models import parse_items

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
TOTP = "otpauth://totp/Example:me?secret=JBSWY3DPEHPK3PXP"

# strong, distinct passwords (must never be flagged by the heuristics)
SHARED_STRONG = "Vq7#mK2$Lp9!Xr4@"
SHARED_STRONG_2 = "Hj4@rT8#zX2$cV6!"
UNIQUE_STRONG = "Zt8%nW3&Gy6^Bu1*"
UNIQUE_STRONG_2 = "Wp5!nQ9@vB3#kF8%"


def raw_login(
    item_id: str,
    name: str,
    password: str,
    *,
    totp: str = "",
    uris: tuple[str, ...] = ("https://example.com",),
    revision: str = "2026-11-01T00:00:00.000Z",
    deleted: str = "",
    folder: str | None = None,
    username: str = "user",
) -> dict:
    return {
        "id": item_id,
        "type": 1,
        "name": name,
        "favorite": False,
        "folderId": folder,
        "revisionDate": revision,
        "creationDate": revision,
        "deletedDate": deleted or None,
        "login": {
            "username": username,
            "password": password,
            "totp": totp or None,
            "uris": [{"uri": uri} for uri in uris],
        },
        "fields": [],
        "notes": "",
        "collectionIds": [],
        "reprompt": 0,
    }


def build_vault_items():
    old_rev = (NOW - timedelta(days=400)).isoformat().replace("+00:00", "Z")
    raw = [
        raw_login("a", "Alpha", SHARED_STRONG, totp=TOTP),
        raw_login(
            "b", "Beta", SHARED_STRONG, uris=("http://beta.example",)
        ),
        raw_login("c", "Gamma", SHARED_STRONG, totp=TOTP, revision=old_rev),
        raw_login("d", "Delta", SHARED_STRONG_2),
        raw_login("e", "Epsilon", SHARED_STRONG_2),
        raw_login("w1", "WeakOne", "abc12345"),
        raw_login("w2", "WeakTwo", "49381726354012"),
        raw_login("w3", "WeakThree", "aaaaaaaaaaaaaa"),
        raw_login("w4", "WeakFour", "mnbvcxz456789"),
        raw_login(
            "o1",
            "OldOne",
            UNIQUE_STRONG_2,
            totp=TOTP,
            revision="2024-01-01T00:00:00.000Z",
        ),
        raw_login("np", "NoPass", ""),
        raw_login("clean", "TotpOnly", UNIQUE_STRONG, totp=TOTP),
        # ignored: not a login and deleted login
        {
            "id": "note",
            "type": 2,
            "name": "Secret note",
            "notes": "password password password",
            "revisionDate": "2020-01-01T00:00:00.000Z",
            "login": None,
            "fields": [],
        },
        raw_login(
            "dead",
            "Deleted login",
            SHARED_STRONG,
            deleted="2026-01-01T00:00:00.000Z",
        ),
    ]
    return parse_items(raw)


def test_analyze() -> None:
    items = build_vault_items()
    report = analyze(items, now=NOW)

    assert report.login_count == 12, report.login_count
    assert len(report.reused_groups) == 2
    first, second = report.reused_groups
    assert first.count == 3
    assert [i.name for i in first.items] == ["Alpha", "Beta", "Gamma"]
    assert first.password_length == len(SHARED_STRONG)
    assert second.count == 2
    assert [i.name for i in second.items] == ["Delta", "Epsilon"]
    assert report.reused_count == 5

    # the plaintext password is stored for comparison only, never in repr()
    assert SHARED_STRONG not in repr(report)
    assert SHARED_STRONG_2 not in repr(report)

    weak = {entry.item.name: entry.reason for entry in report.weak}
    assert weak == {
        "WeakOne": "short (8 chars)",
        "WeakTwo": "digits only",
        "WeakThree": "low variety",
        "WeakFour": "predictable sequence",
    }, weak
    assert SHARED_STRONG not in {w.item.password for w in report.weak}

    assert [i.name for i in report.old] == ["OldOne", "Gamma"]
    assert [link.item.name for link in report.insecure] == ["Beta"]
    assert report.insecure[0].uri == "http://beta.example"
    assert [i.name for i in report.no_password] == ["NoPass"]

    missing = {i.name for i in report.missing_2fa}
    assert missing == {
        "Beta",
        "Delta",
        "Epsilon",
        "WeakOne",
        "WeakTwo",
        "WeakThree",
        "WeakFour",
        "NoPass",
    }, missing

    assert [i.name for i in report.items_for("reused")] == [
        "Alpha",
        "Beta",
        "Gamma",
        "Delta",
        "Epsilon",
    ]
    assert [i.name for i in report.items_for("weak")] == [
        "WeakFour",
        "WeakOne",
        "WeakThree",
        "WeakTwo",
    ]
    assert [i.name for i in report.items_for("old")] == ["OldOne", "Gamma"]
    assert report.count_for("http") == 1
    assert report.count_for("no2fa") == 8
    assert report.items_for("nonsense") == []
    assert 0 <= report.score < 50, report.score
    assert report.score_label == "poor"
    assert report.has_findings is True

    # empty / clean vaults are healthy
    empty = analyze([], now=NOW)
    assert empty.score == 100 and empty.score_label == "excellent"
    assert not empty.has_findings
    assert empty.items_for("reused") == []

    clean = analyze(
        parse_items([raw_login("x", "Clean", UNIQUE_STRONG, totp=TOTP)]),
        now=NOW,
    )
    assert clean.score == 100 and clean.score_label == "excellent"
    assert not clean.reused_groups and not clean.weak and not clean.old
    assert not clean.missing_2fa and not clean.insecure
    assert not clean.has_findings

    # password_weakness edge cases
    assert password_weakness("") is None
    assert password_weakness("x") == "very short (1 chars)"
    assert password_weakness("qwertyui") == "short (8 chars)"
    assert password_weakness("my-password-2026") == "common password pattern"
    assert password_weakness("mnbvcxz456789") == "predictable sequence"
    assert password_weakness("49381726354012") == "digits only"
    assert password_weakness(UNIQUE_STRONG) is None
    assert password_weakness(UNIQUE_STRONG_2) is None
    assert password_weakness(SHARED_STRONG) is None


def test_old_threshold_and_future() -> None:
    # exactly one day shy of the threshold -> not old yet; one day past -> old
    recent = (NOW - timedelta(days=364)).isoformat().replace("+00:00", "Z")
    old = (NOW - timedelta(days=365)).isoformat().replace("+00:00", "Z")
    items = parse_items(
        [
            raw_login("r", "Recent", UNIQUE_STRONG, totp=TOTP, revision=recent),
            raw_login("o", "Old", UNIQUE_STRONG, totp=TOTP, revision=old),
            raw_login(
                "f",
                "Future",
                UNIQUE_STRONG,
                totp=TOTP,
                revision="2027-01-01T00:00:00.000Z",
            ),
        ]
    )
    report = analyze(items, now=NOW)
    assert [i.name for i in report.old] == ["Old"]


def test_case_sensitive_reuse() -> None:
    items = parse_items(
        [
            raw_login("1", "Upper", UNIQUE_STRONG, totp=TOTP),
            raw_login("2", "Lower", UNIQUE_STRONG.lower(), totp=TOTP),
        ]
    )
    report = analyze(items, now=NOW)
    assert report.reused_groups == []


async def test_health_ui() -> None:
    from beautyward.app import BeautyWard

    app = BeautyWard(demo=True, sync_interval=0)
    async with app.run_test(size=(140, 42)) as pilot:
        await pilot.pause(0.5)
        report = app.health
        assert len(report.reused_groups) >= 1
        assert report.reused_count >= 2
        reused_names = {i.name for i in report.items_for("reused")}
        assert {"Netflix", "Steam"} <= reused_names, reused_names
        assert report.items_for("http")

        # sidebar exposes the health filters with matching counts
        sidebar = app.query_one("#sidebar")
        ids = [f.id for f in sidebar.filters if f.kind == "health"]
        assert ids == [
            "health:reused",
            "health:weak",
            "health:old",
            "health:no2fa",
            "health:http",
        ]
        counts = app._counts()
        assert counts["health:reused"] == report.reused_count
        assert counts["health:weak"] == len(report.weak)
        assert counts["health:old"] == len(report.old)
        assert counts["health:no2fa"] == len(report.missing_2fa)
        assert counts["health:http"] == len(report.insecure)

        # quick stats shows a clickable health score chip
        stats_text = str(app.query_one("#quickstats").render())
        assert f"health {report.score}" in stats_text, stats_text

        # `h` opens the report; passwords must never be rendered
        await pilot.press("h")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "HealthScreen", type(app.screen).__name__
        screen = app.screen
        title = str(screen.query_one("#health-title").render())
        summary = str(screen.query_one("#health-summary").render())
        body_text = str(screen.query_one("#health-body-content").render())
        keys_text = str(screen.query_one("#health-keys").render())
        assert "Vault health" in title and f"{report.score}/100" in title
        assert "no Bitwarden premium needed" in summary
        assert "Repeated passwords" in body_text
        assert "items share the same password" in body_text
        assert "Netflix" in body_text and "Steam" in body_text
        assert "DB staging" in body_text and "Uptime monitor" in body_text
        assert "show in table" in body_text
        assert "missing 2FA" in keys_text
        rendered_all = title + summary + body_text + keys_text
        for raw_item in (__import__("beautyward.demo", fromlist=["demo_items"]).demo_items()):
            password = ((raw_item.get("login") or {}).get("password")) or ""
            if password:
                assert password not in rendered_all, f"password leaked for {raw_item['name']}"
        assert "streaming-password" not in str(app.export_screenshot())

        # clicking an item in the report opens its detail view and comes back
        lines = body_text.splitlines()
        line_index = next(
            i for i, line in enumerate(lines) if "Netflix" in line and "•" in line
        )
        x = lines[line_index].index("Netflix") + 2
        await pilot.click("#health-body-content", offset=(x, line_index))
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "ItemScreen"
        assert app.screen.item.name == "Netflix"
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "HealthScreen"

        # `f` / clicking "show in table" applies the reused filter and closes
        await pilot.press("f")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"
        assert app.filter.id == "health:reused"
        table = app.query_one("#items")
        assert table.row_count == report.reused_count
        assert {i.name for i in app._visible_items} == reused_names

        # escape returns to "All items"
        await pilot.press("escape")
        await pilot.pause(0.25)
        assert app.filter.id == "all"
        assert table.row_count == len(app.items)

        # clicking the health chip in the quick stats opens the report again
        stats_text = str(app.query_one("#quickstats").render())
        chip_x = 2 + stats_text.index("health") + 2
        await pilot.click("#quickstats", offset=(chip_x, 1))
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "HealthScreen"
        # clicking the "show in table" link on the repeated-password section
        content = app.screen.query_one("#health-body-content")
        lines = str(content.render()).splitlines()
        link_x = lines[0].index("show in table") + 3
        await pilot.click("#health-body-content", offset=(link_x, 0))
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"
        assert app.filter.id == "health:reused"
        await pilot.press("escape")
        await pilot.pause(0.25)

        # clicking the health filter in the sidebar works with the mouse
        option_index = sidebar.get_option_index("health:reused")
        await pilot.click("#sidebar", offset=(3, option_index + 1))
        await pilot.pause(0.3)
        assert app.filter.id == "health:reused"
        assert table.row_count == report.reused_count

        # `w` inside the report jumps straight to the weak-password filter
        await pilot.press("escape")
        await pilot.pause(0.2)
        await pilot.press("h")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "HealthScreen"
        await pilot.press("w")
        await pilot.pause(0.3)
        assert type(app.screen).__name__ == "Screen"
        assert app.filter.id == "health:weak"
        assert table.row_count == len(report.weak)
        await pilot.press("escape")
        await pilot.pause(0.2)

        # vault updates refresh the health report, counts and current filter
        await pilot.press("h")
        await pilot.pause(0.2)
        await pilot.press("escape")
        await pilot.pause(0.2)
        app._apply_vault(
            [
                raw_login("n1", "New One", SHARED_STRONG, totp=TOTP),
                raw_login("n2", "New Two", SHARED_STRONG, totp=TOTP),
            ],
            [],
            "session",
            "",
            False,
        )
        await pilot.pause(0.3)
        assert app.health.reused_count == 2
        assert {i.name for i in app.health.items_for("reused")} == {
            "New One",
            "New Two",
        }
        assert app._counts()["health:reused"] == 2
        assert app.query_one("#sidebar")._counts["health:reused"] == 2


async def main() -> int:
    test_analyze()
    print("analyze OK")
    test_old_threshold_and_future()
    print("old threshold OK")
    test_case_sensitive_reuse()
    print("case sensitivity OK")
    await test_health_ui()
    print("health UI OK")
    print("HEALTH OK")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except AssertionError as exc:
        print("FAILED:", exc)
        raise SystemExit(1)
