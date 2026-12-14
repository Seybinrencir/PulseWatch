"""What the channels share: the error type, the guarded HTTP request, chat formatting."""

import json
from collections.abc import Callable, Mapping
from typing import Any

from django.conf import settings

from pulsewatch.core.net import net_policy
from pulsewatch.engine.netguard import FetchError, FetchResult, guarded_request

from ..messages import Message

SEND_TIMEOUT_S = 10.0
MAX_RESPONSE_BYTES = 64 * 1024

# Answers of a chat service that a retry cannot change: malformed message, wrong token,
# bot or webhook removed, channel archived.
PERMANENT_STATUSES = frozenset({400, 401, 403, 404, 410})

ICONS = {"down": "🔴", "up": "🟢", "test": "🔔"}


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


def post_to_service(service: str, url: str, payload: dict[str, Any], *, token: str) -> FetchResult:
    """POST a message to a chat service whose URL contains `token`."""
    try:
        return post_json(url, json.dumps(payload, ensure_ascii=False).encode())
    except FetchError as exc:
        raise SendError(f"could not reach {service}: {redact(exc.detail, token)}") from None


def service_error(
    service: str, response: FetchResult, reason: str, *, token: str, retry_after: int | None
) -> SendError:
    """The error for an answer that does not accept the message."""
    return SendError(
        f"{service} answered with {response.status_code}: {redact(reason, token)}",
        permanent=response.status_code in PERMANENT_STATUSES,
        retry_after=retry_after,
    )


def redact(text: str, token: str) -> str:
    """Second line of defence: the text should not contain the token in the first place."""
    return text.replace(token, "***")


def json_object(response: FetchResult) -> dict[str, Any]:
    """The answer's JSON object; empty when it is anything else."""
    try:
        answer = json.loads(response.body)
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def parse_retry_after(value: object) -> int | None:
    """Seconds from a Retry-After header or Telegram's `retry_after`; None if unusable."""
    try:
        seconds = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None  # missing, or the HTTP-date form: our own retry delay applies
    return min(seconds, 24 * 3600) if seconds > 0 else None


def chat_text(message: Message, *, bold: tuple[str, str], escape: Callable[[str], str]) -> str:
    """The message for a chat: icon and bold title, target, then one line per detail.

    `bold` is the markup around the title; `escape` neutralizes the service's own markup
    in everything else.
    """
    start, end = bold
    parts = [f"{ICONS[message.event]} {start}{escape(message.title)}{end}"]
    if message.target:
        parts.append(escape(message.target))
    parts += [f"{escape(label)}: {escape(value)}" for label, value in message.lines]
    return "\n".join(parts)
