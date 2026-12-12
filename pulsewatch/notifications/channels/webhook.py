"""Generic webhook: a JSON POST, signed with HMAC-SHA256 when the channel has a secret."""

import hashlib
import hmac
import json

from django.utils import timezone

from pulsewatch.engine.netguard import FetchError
from pulsewatch.engine.types import ErrorType

from ..messages import Message
from ..models import NotificationChannel
from .base import SendError, parse_retry_after, post_json

SIGNATURE_HEADER = "X-PulseWatch-Signature"


def send(channel: NotificationChannel, message: Message) -> None:
    url = channel.config.get("url")
    if not url:
        raise SendError("the channel has no URL", permanent=True)
    body = json.dumps(
        {
            "event": message.event,
            "sent_at": timezone.now().isoformat(),
            "title": message.title,
            "message": message.text(),
            **message.data,
        },
        ensure_ascii=False,
    ).encode()
    headers = {}
    secret = channel.config.get("secret")
    if secret:
        headers[SIGNATURE_HEADER] = sign(secret, body)

    try:
        response = post_json(url, body, headers)
    except FetchError as exc:
        raise SendError(exc.detail, permanent=exc.error_type == ErrorType.BLOCKED) from None

    status = response.status_code
    if 200 <= status < 300:
        return
    if 300 <= status < 400:
        raise SendError(
            f"the webhook answered with redirect {status}; redirects are not followed, "
            "enter the final URL"
        )
    raise SendError(
        f"the webhook answered with status {status}",
        retry_after=parse_retry_after(response.headers.get("retry-after")),
    )


def sign(secret: str, body: bytes) -> str:
    """Value of the signature header: the receiver computes the same over the raw body."""
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
