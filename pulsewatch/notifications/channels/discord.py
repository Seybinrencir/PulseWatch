"""Discord channel: one call of a channel webhook.

The webhook URL is itself the secret: whoever knows it can post. It must never reach a log
line or an error.
"""

import re

from ..messages import Message
from ..models import NotificationChannel
from .base import (
    SendError,
    chat_text,
    json_object,
    parse_retry_after,
    post_to_service,
    service_error,
)

# https://discord.com/api/webhooks/<id>/<token>
WEBHOOK_URL = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d{1,2}/)?webhooks/"
    r"\d{1,20}/(?P<token>[A-Za-z0-9_-]{1,200})"
)
# What starts formatting, a mention or a link. Without the "://", Discord would link a URL
# in a monitor name together with the backslashes of its escaped underscores.
_MARKUP = re.compile(r"[\\*_~`|<\[]|:(?=//)")


def send(channel: NotificationChannel, message: Message) -> None:
    url = WEBHOOK_URL.fullmatch(channel.config.get("webhook_url", ""))
    if url is None:
        raise SendError("the channel has no valid webhook URL", permanent=True)
    payload = {
        "content": chat_text(message, bold=("**", "**"), escape=_escape),
        "allowed_mentions": {"parse": []},  # "@everyone" in a name alerts nobody
    }
    # Without `wait`, Discord answers before it knows whether the message can be posted.
    response = post_to_service("Discord", f"{url[0]}?wait=true", payload, token=url["token"])
    if response.status_code in (200, 204):
        return
    raise service_error(
        "Discord",
        response,
        str(json_object(response).get("message") or "no description"),
        token=url["token"],
        retry_after=parse_retry_after(response.headers.get("retry-after")),
    )


def _escape(text: str) -> str:
    if text.startswith(("http://", "https://")) and not re.search(r"[\s<>]", text):
        return f"<{text}>"  # a link without a preview
    return _MARKUP.sub(r"\\\g<0>", text)
