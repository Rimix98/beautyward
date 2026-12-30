"""Local password / passphrase generator (uses the ``secrets`` module)."""

from __future__ import annotations

import math
import secrets
import string

from ._native import core as _core

__all__ = [
    "AMBIGUOUS",
    "generate_password",
    "generate_passphrase",
    "password_strength",
]

AMBIGUOUS = "O0oIl1|`'\"{}[]()/\\"
SYMBOLS = "!@#$%^&*()-_=+[]{};:,.?/"

# 160 common English words -> ~7.3 bits of entropy per word.
_WORDS = (
    "acorn amber anchor apple arrow atlas autumn badge bamboo beacon berry "
    "biscuit blossom breeze bridge bucket butter cactus camel candle canyon "
    "carrot castle cedar cherry cinder citrus clay cliff cloud cobalt coffee "
    "comet coral cotton crane crystal daisy dawn delta desert diamond dolphin "
    "donkey dragon echo ember falcon feather fern flame flint forest fossil "
    "frost galaxy garden gecko ginger glacier grape harbor hazel honey horizon "
    "island ivory jade jaguar jasmine jungle kettle kite lagoon lantern lemon "
    "lilac linen lizard lotus lunar magnet mango maple marble meadow melon "
    "meteor mint mirror mist monkey mountain nectar nickel night noodle ocean "
    "olive onyx opal orbit orchid otter oyster panda papaya parrot pebble "
    "pelican pepper pine planet plum pocket pony poppy prairie prism pumpkin "
    "quartz quill rabbit radar raven reef ribbon river robin rocket ruby "
    "saddle saffron sage salmon sapphire satin shadow shell silver sky slate "
    "smoke spark spice spring spruce squash star stone storm sugar summit "
    "sunset swamp tangelo tawny temple thunder tiger timber topaz trail tulip "
    "tundra turtle valley vanilla velvet violet walnut willow window winter "
    "wolf yarrow zebra zephyr zinc"
).split()

_SYMBOLS = SYMBOLS


def generate_password(
    length: int = 20,
    *,
    uppercase: bool = True,
    lowercase: bool = True,
    digits: bool = True,
    symbols: bool = True,
    avoid_ambiguous: bool = False,
) -> str:
    """Return a random password containing at least one of each chosen class."""
    length = max(8, int(length))
    pools: list[str] = []
    if uppercase:
        pools.append(string.ascii_uppercase)
    if lowercase:
        pools.append(string.ascii_lowercase)
    if digits:
        pools.append(string.digits)
    if symbols:
        pools.append(_SYMBOLS)
    if not pools:
        raise ValueError("select at least one character type")
    if avoid_ambiguous:
        pools = ["".join(c for c in pool if c not in AMBIGUOUS) for pool in pools]

    # guarantee one character from every selected pool
    chars = [secrets.choice(pool) for pool in pools]
    combined = "".join(pools)
    chars.extend(secrets.choice(combined) for _ in range(length - len(chars)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def generate_passphrase(
    words: int = 5,
    *,
    separator: str = "-",
    capitalize: bool = True,
    include_number: bool = True,
) -> str:
    """Return a diceware-style passphrase from the built-in word list."""
    words = max(3, int(words))
    chosen = [secrets.choice(_WORDS) for _ in range(words)]
    if capitalize:
        chosen = [word.capitalize() for word in chosen]
    if include_number:
        chosen.append(str(secrets.randbelow(100)))
    return separator.join(chosen)


def password_strength(password: str) -> tuple[int, str, float]:
    """Return ``(score 0-4, label, estimated entropy bits)``."""
    if _core is not None and isinstance(password, str) and password.isascii():
        try:
            return _core.password_strength(password)
        except Exception:  # noqa: BLE001 - fall through to pure Python
            pass
    if not password:
        return 0, "empty", 0.0
    pool = 0
    if any(c.islower() for c in password):
        pool += 26
    if any(c.isupper() for c in password):
        pool += 26
    if any(c.isdigit() for c in password):
        pool += 10
    if any(not c.isalnum() for c in password):
        pool += len(SYMBOLS)
    entropy = len(password) * math.log2(pool) if pool else 0.0
    if entropy >= 90:
        score, label = 4, "excellent"
    elif entropy >= 65:
        score, label = 3, "strong"
    elif entropy >= 45:
        score, label = 2, "good"
    elif entropy >= 25:
        score, label = 1, "fair"
    else:
        score, label = 0, "weak"
    return score, label, entropy
