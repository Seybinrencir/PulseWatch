"""Slack channel: one call of an incoming webhook.

The webhook URL is itself the secret: whoever knows it can post. It must never reach a log
line or an error.
"""

import re
from html import escape

from ..messages import Message
from ..models import NotificationChannel
from .base import SendError, chat_text, parse_retry_after, post_to_service, service_error

# https://hooks.slack.com/services/T.../B.../<token>
WEBHOOK_URL = re.compile(
    r"https://hooks\.slack(?:-gov)?\.com/services/"
    r"[A-Za-z0-9]{1,30}/[A-Za-z0-9]{1,30}/(?P<token>[A-Za-z0-9]{1,100})"
)
# Slack explains errors with a word such as "channel_is_archived".
_ERROR_CODE = re.compile(rb"[a-z_]{1,80}")


def send(channel: NotificationChannel, message: Message) -> None:
    url = WEBHOOK_URL.fullmatch(channel.config.get("webhook_url", ""))
    if url is None:
        raise SendError("the channel has no valid webhook URL", permanent=True)
    payload = {
        "text": chat_text(message, bold=("*", "*"), escape=_escape),
        # Otherwise Slack's servers fetch the monitored URL for a preview.
        "unfurl_links": False,
        "unfurl_media": False,
    }
    response = post_to_service("Slack", url[0], payload, token=url["token"])
    if response.status_code == 200:
        return
    reason = _ERROR_CODE.fullmatch(response.body.strip())
    raise service_error(
        "Slack",
        response,
        reason[0].decode() if reason else "no description",
        token=url["token"],
        retry_after=parse_retry_after(response.headers.get("retry-after")),
    )


def _escape(text: str) -> str:
    """Slack reserves &, < and > for links and mentions."""
    return escape(text, quote=False)
