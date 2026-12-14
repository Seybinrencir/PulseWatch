"""Who may see a private status page: its owner and everyone who has its private link.

The link ends in "#<token>". Browsers do not send that part, so the token cannot end up in
an access log, neither ours nor the one of a reverse proxy; static/js/status-access.js
posts it to the page instead. We keep only its SHA-256, which is enough for a random token
of 256 bits. Once checked, the session remembers the hash: as soon as the page gets a new
link, visitors who came with the old one are locked out.
"""

import hashlib
import secrets

from django.http import HttpRequest
from django.utils.crypto import constant_time_compare

from .models import StatusPage


def renew_token(page: StatusPage) -> str:
    """Give the page a new token, unsaved, and return it. It cannot be shown again."""
    token = secrets.token_urlsafe(32)
    page.access_token_hash = _hash(token)
    return token


def may_view(request: HttpRequest, page: StatusPage) -> bool:
    if page.is_public or page.owner_id == request.user.pk:
        return True
    return _matches(page, request.session.get(_session_key(page), ""))


def unlock(request: HttpRequest, page: StatusPage, token: str) -> bool:
    """Open the page for this browser session if the token is the right one."""
    if not _matches(page, _hash(token)):
        return False
    request.session.cycle_key()  # a session ID that someone else planted gains nothing
    request.session[_session_key(page)] = page.access_token_hash
    return True


def _matches(page: StatusPage, token_hash: str) -> bool:
    # Without a token of its own a private page is closed, also to an empty hash.
    return bool(page.access_token_hash) and constant_time_compare(
        token_hash, page.access_token_hash
    )


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _session_key(page: StatusPage) -> str:
    return f"status-page-{page.pk}"
