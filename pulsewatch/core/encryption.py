"""Fernet encryption for secrets at rest (AGENTS.md 5.6).

`FERNET_KEY` holds one key, or several separated by commas for key rotation: the first
key encrypts, every key can decrypt. To rotate, put a new key first, keep the old one
after it, and re-save the affected rows.
"""

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class DecryptionError(Exception):
    """Stored data could not be decrypted (wrong or missing FERNET_KEY)."""


def _keys(value: str) -> list[str]:
    return [key.strip() for key in value.split(",") if key.strip()]


@lru_cache(maxsize=4)
def _fernet_for(value: str) -> MultiFernet:
    keys = _keys(value)
    if not keys:
        raise ImproperlyConfigured(
            "FERNET_KEY is not set. Run scripts/init-env.sh or add it to .env."
        )
    try:
        return MultiFernet([Fernet(key) for key in keys])
    except ValueError:
        raise ImproperlyConfigured(
            "FERNET_KEY must be 32 url-safe base64-encoded bytes (comma-separate several "
            "keys for rotation)."
        ) from None


def get_fernet() -> MultiFernet:
    return _fernet_for(settings.FERNET_KEY)


def encrypt(plaintext: str) -> str:
    return get_fernet().encrypt(plaintext.encode()).decode("ascii")


def decrypt(token: str) -> str:
    try:
        return get_fernet().decrypt(token.encode("ascii")).decode()
    except (InvalidToken, UnicodeError):
        # Never include the token or plaintext in the message.
        raise DecryptionError(
            "Could not decrypt a stored secret: FERNET_KEY does not match the key it was "
            "encrypted with."
        ) from None
