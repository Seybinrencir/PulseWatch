"""Login rate limiting (AGENTS.md 5.6).

Failed logins are counted per username and address, and per address alone (one client
trying many usernames). Once a limit is reached, further logins are refused without
looking at the password until the window ends. The check sits in the authentication
backend, so it covers the login page and the Django admin alike.

Counters live in the cache: Redis in production, shared by all web processes. If the cache
is unreachable, logins are allowed: losing Redis must not lock the admin out.
"""

import hashlib
import logging
from typing import Any

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.dispatch import receiver
from django.http import HttpRequest

logger = logging.getLogger(__name__)


class RateLimitedBackend(ModelBackend):
    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: Any,
    ) -> Any:
        if request is not None and username and is_blocked(request, username):
            raise PermissionDenied  # tells Django to stop and report a failed login
        return super().authenticate(request, username=username, password=password, **kwargs)


def is_blocked(request: HttpRequest, username: str) -> bool:
    user_key, address_key = _keys(request, username)
    try:
        counts = cache.get_many([user_key, address_key])
    except Exception as exc:
        logger.warning("Login rate limit unavailable (%s)", type(exc).__name__)
        return False
    return bool(
        counts.get(user_key, 0) >= settings.LOGIN_FAILURE_LIMIT
        or counts.get(address_key, 0) >= settings.LOGIN_FAILURE_LIMIT_PER_ADDRESS
    )


def client_address(request: HttpRequest) -> str:
    """The client's address, as far as it can be trusted.

    X-Forwarded-For can be forged by the client; only the entries appended by our own
    proxies count, so TRUSTED_PROXY_COUNT says how many to step back from the end.
    """
    remote = str(request.META.get("REMOTE_ADDR", ""))
    proxies = settings.TRUSTED_PROXY_COUNT
    if proxies < 1:
        return remote
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")
    if len(forwarded) < proxies:
        return remote
    return forwarded[-proxies].strip() or remote


@receiver(user_login_failed)
def _count_failure(
    sender: Any, credentials: dict[str, Any], request: HttpRequest | None = None, **kwargs: Any
) -> None:
    username = credentials.get("username")
    if request is None or not username:
        return
    try:
        for key in _keys(request, username):
            # add() starts the window; incr() keeps its end, so it never slides forward.
            if not cache.add(key, 1, timeout=settings.LOGIN_FAILURE_WINDOW_S):
                cache.incr(key)
    except ValueError:
        pass  # the window ended between the two calls
    except Exception as exc:
        logger.warning("Login rate limit unavailable (%s)", type(exc).__name__)


@receiver(user_logged_in)
def _forget_failures(sender: Any, request: HttpRequest, user: Any, **kwargs: Any) -> None:
    try:
        cache.delete(_keys(request, user.get_username())[0])
    except Exception as exc:
        logger.warning("Login rate limit unavailable (%s)", type(exc).__name__)


def _keys(request: HttpRequest, username: str) -> tuple[str, str]:
    """Cache keys for (username + address, address). Hashed: user input stays out of keys."""
    address = client_address(request)
    name = username.strip().lower()
    return _key("user", f"{name}\n{address}"), _key("address", address)


def _key(kind: str, value: str) -> str:
    return f"login-failures:{kind}:{hashlib.sha256(value.encode()).hexdigest()}"
