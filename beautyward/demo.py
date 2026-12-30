"""A fake vault used by ``beaw --demo`` (and by the test-suite).

It mimics the exact structure produced by ``bw list items`` so the whole
parsing / rendering pipeline is exercised.
"""

from __future__ import annotations

import hashlib
from typing import Any


def _demo_id(name: str) -> str:
    """Deterministic id for demo entries (stable across processes/restarts)."""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:10]
    return f"demo-{digest}"


FOLDERS: list[dict[str, Any]] = [
    {"id": "f-work", "name": "Work"},
    {"id": "f-personal", "name": "Personal"},
    {"id": "f-finance", "name": "Finance"},
    {"id": "f-selfhost", "name": "Self-hosted"},
]


def _login(name, username, password, *uris, folder=None, favorite=False, totp="",
           notes="", fields=None, reprompt=0, revision="2026-01-14T09:30:00.000Z",
           history=None):
    raw = {
        "id": _demo_id(name),
        "type": 1,
        "name": name,
        "favorite": favorite,
        "folderId": folder,
        "notes": notes or None,
        "fields": fields or [],
        "login": {
            "uris": [{"uri": u, "match": None} for u in uris],
            "username": username,
            "password": password,
            "totp": totp or None,
        },
        "collectionIds": [],
        "reprompt": reprompt,
        "creationDate": "2025-03-01T10:00:00.000Z",
        "revisionDate": revision,
    }
    if history:
        raw["passwordHistory"] = list(history)
    return raw


def _note(name, text, folder=None, favorite=False, fields=None):
    return {
        "id": _demo_id(name),
        "type": 2,
        "name": name,
        "favorite": favorite,
        "folderId": folder,
        "notes": text,
        "fields": fields or [],
        "secureNote": {"type": 0},
        "collectionIds": [],
        "reprompt": 0,
        "creationDate": "2025-04-02T12:00:00.000Z",
        "revisionDate": "2026-02-20T18:00:00.000Z",
    }


def _card(name, brand, number, holder, exp_month, exp_year, cvv, folder=None, favorite=False):
    return {
        "id": _demo_id(name),
        "type": 3,
        "name": name,
        "favorite": favorite,
        "folderId": folder,
        "notes": None,
        "fields": [],
        "card": {
            "cardholderName": holder,
            "brand": brand,
            "number": number,
            "expMonth": exp_month,
            "expYear": exp_year,
            "code": cvv,
        },
        "collectionIds": [],
        "reprompt": 1,
        "creationDate": "2025-05-11T08:15:00.000Z",
        "revisionDate": "2026-03-03T11:45:00.000Z",
    }


def _identity(name, first, last, email, company="", folder=None, favorite=False):
    return {
        "id": _demo_id(name),
        "type": 4,
        "name": name,
        "favorite": favorite,
        "folderId": folder,
        "notes": None,
        "fields": [],
        "identity": {
            "title": "",
            "firstName": first,
            "middleName": "",
            "lastName": last,
            "company": company,
            "email": email,
            "phone": "+49 170 000 0000",
            "username": f"{first[0].lower()}{last.lower()}",
            "address1": "Musterstrasse 12",
            "city": "Berlin",
            "postalCode": "10115",
            "country": "Germany",
            "ssn": "",
            "passportNumber": "",
            "licenseNumber": "",
        },
        "collectionIds": [],
        "reprompt": 0,
        "creationDate": "2025-06-21T16:00:00.000Z",
        "revisionDate": "2026-04-18T20:10:00.000Z",
    }


ITEMS: list[dict[str, Any]] = [
    _login("GitHub", "octocat", "ghp_Xk2mQ9vRt7bLp4Za", "https://github.com",
           "androidapp://com.github.android", folder="f-work", favorite=True,
           totp="otpauth://totp/GitHub:octocat?secret=JBSWY3DPEHPK3PXP",
           notes="Personal access tokens live in Settings → Developer settings.",
           fields=[{"name": "token scope", "value": "repo, workflow", "type": 0}],
           history=[
               {"lastUsedDate": "2025-11-02T10:00:00.000Z",
                "password": "ghp_OldToken9vQx2Lm8"},
               {"lastUsedDate": "2024-06-18T08:30:00.000Z",
                "password": "ghp_LegacyToken4Kp7Rt1"},
           ]),
    _login("Google", "rimixmail@proton.me", "correct-horse-battery",
           "https://accounts.google.com", folder="f-personal", favorite=True,
           totp="otpauth://totp/Google:rimixmail@proton.me?secret=KRSXG5CTMVRXEZLU"),
    _login("AWS Console", "admin", "S3cr3t-Access-Key!42",
           "https://console.aws.amazon.com", "https://signin.aws.amazon.com",
           folder="f-work",
           notes="Root account - use only for billing.",
           fields=[{"name": "account id", "value": "1234-5678-9012", "type": 0},
                   {"name": "mfa seed", "value": "JBSWY3DPEHPK3PXP", "type": 1}]),
    _login("Proton Mail", "rimixmail@proton.me", "mailbox-passphrase-9988",
           "https://mail.proton.me", folder="f-personal", favorite=True,
           totp="otpauth://totp/Proton:rimixmail@proton.me?secret=NBSWY3DPEB3W64TMMQ"),
    _login("Home NAS", "rimix", "nas-admin-pw", "https://nas.lan:5001",
           "http://192.168.1.10", folder="f-selfhost",
           notes="Web UI on port 5001, SSH on 22.",
           fields=[{"name": "pin", "value": "4711", "type": 1}],
           revision="2024-03-10T08:00:00.000Z"),
    _login("Netflix", "family@example.com", "streaming-password",
           "https://www.netflix.com", folder="f-personal"),
    _login("Local Git server", "git", "git-deploy-key", "https://git.lan",
           folder="f-selfhost", favorite=False),
    _login("Steam", "rimix", "streaming-password", "https://store.steampowered.com",
           "https://steamcommunity.com", folder="f-personal",
           totp="otpauth://totp/Steam:rimix?secret=GBSV4ZJZ"),
    _login("DB staging", "deploy", "p4ssw0rd-staging", "postgresql://db.staging.lan:5432",
           folder="f-work",
           notes="Read-only replica used by the staging cluster.",
           fields=[{"name": "database", "value": "appdb", "type": 0}]),
    _login("OVH panel", "rimix-ovh", "ovh-panel-pw", "https://www.ovh.com",
           folder="f-selfhost"),
    _login("Banking login", "DE12 3456 6789", "bank-2fa-pin", "https://banking.example.de",
           folder="f-finance", favorite=True, reprompt=True,
           fields=[{"name": "pin", "value": "•••", "type": 1}]),
    _login("PayPal", "rimixmail@proton.me", "paypal-pw-2026", "https://www.paypal.com",
           folder="f-finance", reprompt=True),
    _login("Kraken", "rimix", "exchange-pw", "https://kraken.com", folder="f-finance",
           totp="otpauth://totp/Kraken:rimix?secret=HBSWY3DPEHPK3PXP",
           notes="Withdrawals require a 24h delay."),
    _login("Uptime monitor", "admin", "p4ssw0rd-staging", "https://status.lan",
           folder="f-selfhost"),
    _login("Jira", "rimix", "jira-sso-password", "https://acme.atlassian.net",
           folder="f-work"),
    _note("Recovery codes", "GitHub: 1a2b-3c4d, 5e6f-7g8h\n"
          "Google: abcd-efgh-ijkl\nStore printed copy in the safe.",
          folder="f-personal", favorite=True),
    _note("Server rack layout", "Rack A: router, patch panel, switch\n"
          "Rack B: NAS, UPS\nPower budget: 2x 800W UPS.",
          folder="f-selfhost"),
    _note("Wifi passwords", "2.4GHz: lan-password-2016\n5GHz: lan-password-5g",
          folder="f-personal", fields=[{"name": "guest", "value": "guest-wl4n", "type": 0}]),
    _note("Car documents", "Plate: B-XY 1234\nInsurance: policy 887123\n"
          "Service every 15000 km.", folder="f-personal"),
    _note("Deployment checklist", "1. run tests\n2. bump version\n3. ./deploy.sh prod\n"
          "4. verify health endpoint", folder="f-work"),
    _card("Visa debit", "Visa", "4111111111111111", "Max Mustermann", "07", "2029",
          "123", folder="f-finance", favorite=True),
    _card("Mastercard", "Mastercard", "5500005555555599", "Max Mustermann", "11",
          "2027", "456", folder="f-finance"),
    _card("Business AMEX", "Amex", "378282246310005", "ACME GmbH", "02", "2028",
          "789", folder="f-work"),
    _identity("Passport", "Max", "Mustermann", "rimixmail@proton.me",
              company="", folder="f-personal", favorite=True),
    _identity("Business address", "Max", "Mustermann", "max@acme.example",
              company="ACME GmbH", folder="f-work"),
    _identity("Insurance contact", "Erika", "Musterfrau", "erika@example.de",
              folder="f-personal"),
]


# Archived sample entries: kept separate from ITEMS so the default "All items"
# counts (26 items, 15 logins, 7 favorites) stay unchanged.
ARCHIVE_ITEMS: list[dict[str, Any]] = [
    _login(
        "Old forum account",
        "old-user",
        "streaming-password",
        "http://forum.example.org",
        folder="f-personal",
        favorite=False,
        notes="No longer used - archived after moving to the new forum.",
        revision="2023-05-04T12:00:00.000Z",
    ),
    _note(
        "2019 server notes",
        "Retired rack documentation. Kept only for reference.",
        folder="f-selfhost",
        favorite=False,
    ),
]
for _raw in ARCHIVE_ITEMS:
    _raw["archivedDate"] = "2025-01-02T08:00:00.000Z"


def demo_items() -> list[dict[str, Any]]:
    """Return a fresh copy of the demo item list."""
    import copy

    return copy.deepcopy(ITEMS)


def demo_archive_items() -> list[dict[str, Any]]:
    """Return a fresh copy of the archived demo items (premium demo)."""
    import copy

    return copy.deepcopy(ARCHIVE_ITEMS)


def demo_folders() -> list[dict[str, Any]]:
    import copy

    return copy.deepcopy(FOLDERS)
