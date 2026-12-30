"""Local vault health check.

Everything here works on the items already read through ``bw list items``:
no Bitwarden API calls are made and no premium subscription is needed to see
reused passwords, weak passwords, old passwords, missing 2FA or plain-http
URLs.  Passwords are only compared / scored in memory and are never rendered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable

from ._native import core as _core
from .models import Item, ItemType
from .themes import c

__all__ = [
    "OLD_DAYS",
    "ReusedGroup",
    "WeakPassword",
    "InsecureURL",
    "HealthReport",
    "password_weakness",
    "analyze",
    "report_to_dict",
    "format_report",
]

OLD_DAYS = 365
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1

# common words / classic passwords that make an otherwise long password weak
_COMMON_FRAGMENTS = (
    "password",
    "passw0rd",
    "p@ssw0rd",
    "p4ssw0rd",
    "123456",
    "654321",
    "qwerty",
    "letmein",
    "welcome",
    "admin",
    "iloveyou",
    "abc123",
    "111111",
    "000000",
    "dragon",
    "monkey",
    "master",
    "login",
    "football",
    "sunshine",
    "princess",
    "trustno1",
)

_SEQUENCES = (
    "0123",
    "1234",
    "2345",
    "3456",
    "4567",
    "5678",
    "6789",
    "7890",
    "abcd",
    "bcde",
    "cdef",
    "qwer",
    "wert",
    "asdf",
    "sdfg",
    "zxcv",
    "xcvb",
)


@dataclass(slots=True)
class ReusedGroup:
    """All logins that share the exact same non-empty password."""

    password: str = field(repr=False)
    items: list[Item] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def password_length(self) -> int:
        return len(self.password)


@dataclass(slots=True)
class WeakPassword:
    item: Item
    reason: str


@dataclass(slots=True)
class InsecureURL:
    item: Item
    uri: str


@dataclass(slots=True)
class HealthReport:
    """Result of :func:`analyze` for one vault snapshot."""

    items: list[Item] = field(default_factory=list)  # active login items
    reused_groups: list[ReusedGroup] = field(default_factory=list)
    weak: list[WeakPassword] = field(default_factory=list)
    old: list[Item] = field(default_factory=list)
    missing_2fa: list[Item] = field(default_factory=list)
    insecure: list[InsecureURL] = field(default_factory=list)
    no_password: list[Item] = field(default_factory=list)

    # ------------------------------------------------------------ counts
    @property
    def login_count(self) -> int:
        return len(self.items)

    @property
    def reused_count(self) -> int:
        return sum(group.count for group in self.reused_groups)

    @property
    def has_findings(self) -> bool:
        return bool(
            self.reused_groups
            or self.weak
            or self.old
            or self.missing_2fa
            or self.insecure
        )

    # ------------------------------------------------------------- score
    @property
    def score(self) -> int:
        """0-100 score weighted by how many logins are affected."""
        if not self.items:
            return 100
        reused = {i.id for g in self.reused_groups for i in g.items}
        weak = {w.item.id for w in self.weak}
        old = {i.id for i in self.old}
        total = 0.0
        for item in self.items:
            weight = 0.0
            if item.id in reused:
                weight = max(weight, 1.0)
            if item.id in weak:
                weight = max(weight, 0.7)
            if item.id in old:
                weight = max(weight, 0.3)
            total += weight
        return max(0, min(100, round(100 * (1 - total / len(self.items)))))

    @property
    def score_label(self) -> str:
        value = self.score
        if value >= 90:
            return "excellent"
        if value >= 75:
            return "good"
        if value >= 50:
            return "fair"
        return "poor"

    @property
    def score_color(self) -> str:
        value = self.score
        if value >= 90:
            return c("#9ece6a")
        if value >= 75:
            return c("#7dcfff")
        if value >= 50:
            return c("#e0af68")
        return c("#f7768e")

    # ----------------------------------------------------------- filters
    def items_for(self, check: str) -> list[Item]:
        """Items belonging to a sidebar health check key."""
        if check == "reused":
            out: list[Item] = []
            for group in self.reused_groups:
                out.extend(group.items)
            return list(out)
        if check == "weak":
            return [entry.item for entry in self.weak]
        if check == "old":
            return list(self.old)
        if check == "no2fa":
            return list(self.missing_2fa)
        if check == "http":
            return [entry.item for entry in self.insecure]
        return []

    def count_for(self, check: str) -> int:
        return len(self.items_for(check))

    def id_map(self) -> dict[str, set[str]]:
        """Health check key -> item ids, used by ``is:`` search terms."""
        return {
            check: {item.id for item in self.items_for(check)}
            for check in ("reused", "weak", "old", "no2fa", "http")
        }


def password_weakness(password: str) -> str | None:
    """Return a short human readable reason, or ``None`` if it looks fine."""
    if _core is not None and isinstance(password, str) and password.isascii():
        return _core.password_weakness(password)
    if not password:
        return None
    length = len(password)
    if length < 8:
        return f"very short ({length} chars)"
    if length < 12:
        return f"short ({length} chars)"
    low = password.casefold()
    for fragment in _COMMON_FRAGMENTS:
        if fragment in low:
            return "common password pattern"
    if password.isdigit():
        return "digits only"
    if len(set(password)) <= 4:
        return "low variety"
    for sequence in _SEQUENCES:
        if sequence in low:
            return "predictable sequence"
    return None


def _parse_timestamp(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _first_http_uri(item: Item) -> str:
    for uri in item.uris:
        if uri.strip().lower().startswith("http://"):
            return uri
    return ""


def analyze(
    items: Iterable[Item],
    *,
    now: datetime | None = None,
    old_days: int = OLD_DAYS,
) -> HealthReport:
    """Run all local health checks over *items* (archived and trashed are ignored)."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    logins = sorted(
        (
            item
            for item in items
            if item.type is ItemType.LOGIN
            and not item.is_deleted
            and not item.is_archived
        ),
        key=lambda item: item.sort_key,
    )

    if (
        _core is not None
        and isinstance(old_days, int)
        and _I64_MIN <= old_days <= _I64_MAX
    ):
        delta = current - _EPOCH
        now_us = (
            (delta.days * 86_400 + delta.seconds) * 1_000_000
            + delta.microseconds
        )
        # The Rust side validates its own ASCII/str contract and returns None
        # for exotic inputs, in which case we fall through to pure Python.
        raw = _core.analyze_health_bulk(
            [item.password for item in logins],
            [not item.totp for item in logins],
            [item.revision_date for item in logins],
            [item.uris for item in logins],
            now_us,
            old_days,
        )
        if raw is not None:
            reused_groups = [
                ReusedGroup(
                    password=password,
                    items=[logins[i] for i in indices],
                )
                for password, indices in raw["reused"]
            ]
            reused_groups.sort(
                key=lambda group: (-group.count, group.items[0].sort_key)
            )
            no_password = [logins[i] for i in raw["no_password"]]
            weak = [
                WeakPassword(item=logins[i], reason=reason)
                for i, reason in raw["weak"]
            ]
            old = [logins[i] for i in raw["old"]]
            missing_2fa = [logins[i] for i in raw["missing_2fa"]]
            insecure = [
                InsecureURL(item=logins[i], uri=uri)
                for i, uri in raw["insecure"]
            ]
            old.sort(
                key=lambda item: (item.revision_date or "", item.name.casefold())
            )
            return HealthReport(
                items=logins,
                reused_groups=reused_groups,
                weak=weak,
                old=old,
                missing_2fa=missing_2fa,
                insecure=insecure,
                no_password=no_password,
            )

    # ------------------------------------------------- reused passwords
    by_password: dict[str, list[Item]] = {}
    no_password: list[Item] = []
    for item in logins:
        if item.password:
            by_password.setdefault(item.password, []).append(item)
        else:
            no_password.append(item)

    reused_groups = [
        ReusedGroup(password=password, items=group)
        for password, group in by_password.items()
        if len(group) > 1
    ]
    reused_groups.sort(key=lambda group: (-group.count, group.items[0].sort_key))

    # ------------------------------------------------- weak / old / 2FA
    weak: list[WeakPassword] = []
    old: list[Item] = []
    missing_2fa: list[Item] = []
    insecure: list[InsecureURL] = []

    for item in logins:
        reason = password_weakness(item.password)
        if reason is not None:
            weak.append(WeakPassword(item=item, reason=reason))

        revised = _parse_timestamp(item.revision_date)
        if revised is not None and (current - revised).days >= old_days:
            old.append(item)

        if not item.totp:
            missing_2fa.append(item)

        http_uri = _first_http_uri(item)
        if http_uri:
            insecure.append(InsecureURL(item=item, uri=http_uri))

    old.sort(key=lambda item: (item.revision_date or "", item.name.casefold()))

    return HealthReport(
        items=logins,
        reused_groups=reused_groups,
        weak=weak,
        old=old,
        missing_2fa=missing_2fa,
        insecure=insecure,
        no_password=no_password,
    )


def report_to_dict(report: HealthReport) -> dict:
    """JSON-friendly report.  Passwords (and even their text) are never included."""
    return {
        "score": report.score,
        "label": report.score_label,
        "logins": report.login_count,
        "reused_groups": [
            {
                "count": group.count,
                "password_length": group.password_length,
                "items": [item.name for item in group.items],
            }
            for group in report.reused_groups
        ],
        "reused_items": [item.name for item in report.items_for("reused")],
        "weak": [
            {"name": entry.item.name, "reason": entry.reason}
            for entry in report.weak
        ],
        "old": [
            {
                "name": item.name,
                "modified": (item.revision_date or "")[:10],
            }
            for item in report.old
        ],
        "missing_2fa": [item.name for item in report.missing_2fa],
        "insecure": [
            {"name": entry.item.name, "uri": entry.uri}
            for entry in report.insecure
        ],
    }


def format_report(report: HealthReport) -> str:
    """Plain-text report for ``beaw --health``."""
    lines: list[str] = []
    lines.append(
        f"Vault health: {report.score}/100 {report.score_label} "
        f"({report.login_count} logins checked)"
    )
    lines.append(
        f"{len(report.reused_groups)} reused group(s) "
        f"({report.reused_count} items) · {len(report.weak)} weak · "
        f"{len(report.old)} old · {len(report.missing_2fa)} missing 2FA · "
        f"{len(report.insecure)} insecure URL(s)"
    )
    lines.append("")

    lines.append("Repeated passwords:")
    if report.reused_groups:
        for group in report.reused_groups:
            names = ", ".join(item.name for item in group.items)
            lines.append(
                f"  {group.count} items share the same password "
                f"({group.password_length} chars): {names}"
            )
    else:
        lines.append("  none")

    lines.append("")
    lines.append("Weak passwords:")
    if report.weak:
        for entry in report.weak:
            lines.append(f"  {entry.item.name} — {entry.reason}")
    else:
        lines.append("  none")

    lines.append("")
    lines.append(f"Old passwords (over {OLD_DAYS} days):")
    if report.old:
        for item in report.old:
            modified = (item.revision_date or "")[:10] or "unknown"
            lines.append(f"  {item.name} — modified {modified}")
    else:
        lines.append("  none")

    lines.append("")
    lines.append("Missing 2FA:")
    if report.missing_2fa:
        for item in report.missing_2fa:
            lines.append(f"  {item.name}")
    else:
        lines.append("  none")

    lines.append("")
    lines.append("Unsecured URLs (http://):")
    if report.insecure:
        for entry in report.insecure:
            lines.append(f"  {entry.item.name} — {entry.uri}")
    else:
        lines.append("  none")

    return "\n".join(lines)
