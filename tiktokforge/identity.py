"""Identity material: passwords and the 2FA column secret.

TikTok has no TOTP on fresh web accounts, so the `2Fa` column stores a generated
base32 secret, same convention as LiteForge.
"""

from __future__ import annotations

import base64
import secrets
import string

_UPPER = string.ascii_uppercase
_LOWER = string.ascii_lowercase
_DIGITS = string.digits
_ALNUM = _UPPER + _LOWER + _DIGITS


def password(length: int = 12) -> str:
    """Alphanumeric password with at least one of each class (TikTok rejects some symbols)."""
    length = max(8, length)
    body = [secrets.choice(_UPPER), secrets.choice(_LOWER), secrets.choice(_DIGITS)]
    body += [secrets.choice(_ALNUM) for _ in range(length - 3)]
    secrets.SystemRandom().shuffle(body)
    return "".join(body)


def totp_secret(length: int = 32) -> str:
    """Base32 secret for the 2Fa column (no padding)."""
    raw = secrets.token_bytes(length)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def username_stem() -> str:
    """Handle stem for profile setup, lowercase alphanumeric."""
    alphabet = _LOWER + _DIGITS
    return "".join(secrets.choice(alphabet) for _ in range(10))
