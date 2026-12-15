"""API tokens: what a program sends instead of a password (AGENTS.md 5.12).

A token is "pw_" and 256 random bits. We keep only its SHA-256, which is enough for a
random value of that length; looking it up by the hash takes one query. The token acts
with the current role of its user, so a new role applies at once, and a locked user's
tokens are gone (services.end_sessions).
"""

import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from .models import ApiToken, User

PREFIX = "pw_"
# last_used_at is a hint for people, not a log: one write a minute is enough.
LAST_USED_STEP = timedelta(minutes=1)


def create_token(user: User, name: str) -> tuple[ApiToken, str]:
    """Save a new token for `user` and return it with its value, which cannot be shown again."""
    value = PREFIX + secrets.token_urlsafe(32)
    token = ApiToken.objects.create(user=user, name=name, token_hash=_hash(value))
    return token, value


def authenticate(value: str) -> User | None:
    """The active user that the token belongs to, if any."""
    if not value.startswith(PREFIX):
        return None
    token = ApiToken.objects.select_related("user").filter(token_hash=_hash(value)).first()
    if token is None or not token.user.is_active:
        return None
    now = timezone.now()
    if token.last_used_at is None or now - token.last_used_at >= LAST_USED_STEP:
        ApiToken.objects.filter(pk=token.pk).update(last_used_at=now)
    return token.user


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
