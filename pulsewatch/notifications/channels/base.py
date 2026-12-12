"""What the channels share: the error type and the guarded HTTP request."""

from collections.abc import Mapping

from django.conf import settings

from pulsewatch.core.net import net_policy
from pulsewatch.engine.netguard import FetchResult, guarded_request

SEND_TIMEOUT_S = 10.0
MAX_RESPONSE_BYTES = 64 * 1024


class SendError(Exception):
    """A message was not accepted. `detail` is stored and shown: never put a secret in it.

    `permanent` errors are not retried. `retry_after` is the number of seconds the
    receiver asked us to wait.
    """

    def __init__(
        self, detail: str, *, permanent: bool = False, retry_after: int | None = None
    ) -> None:
        self.detail = detail
        self.permanent = permanent
        self.retry_after = retry_after
        super().__init__(detail)


def post_json(url: str, body: bytes, headers: Mapping[str, str] | None = None) -> FetchResult:
    """POST through netguard (AGENTS.md 5.3). Raises FetchError, which never holds the URL.

    Redirects are not followed: a redirected POST may turn into a GET without the body, and
    the signature or token in the request was only meant for this URL.
    """
    return guarded_request(
        "POST",
        url,
        policy=net_policy(),
        timeout_s=SEND_TIMEOUT_S,
        headers={
            "Content-Type": "application/json",
            "User-Agent": settings.PULSEWATCH_USER_AGENT,
            **(headers or {}),
        },
        content=body,
        max_redirects=0,
        max_body_bytes=MAX_RESPONSE_BYTES,
    )


def parse_retry_after(value: object) -> int | None:
    """Seconds from a Retry-After header or Telegram's `retry_after`; None if unusable."""
    try:
        seconds = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None  # missing, or the HTTP-date form: our own retry delay applies
    return min(seconds, 24 * 3600) if seconds > 0 else None
