"""Telegram channel: one Bot API `sendMessage` call.

The request URL contains the bot token, so it must never reach a log line or an error.
Netguard's error details only name the host, and httpx's request log is off (LOGGING).
"""

from html import escape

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

API_URL = "https://api.telegram.org/bot{token}/sendMessage"


def send(channel: NotificationChannel, message: Message) -> None:
    token, chat_id = channel.config.get("bot_token"), channel.config.get("chat_id")
    if not token or not chat_id:
        raise SendError("the channel has no bot token or chat ID", permanent=True)
    payload = {
        "chat_id": chat_id,
        "text": chat_text(message, bold=("<b>", "</b>"), escape=_escape),
        "parse_mode": "HTML",
        # Otherwise Telegram's servers fetch the monitored URL for a preview.
        "link_preview_options": {"is_disabled": True},
    }
    response = post_to_service("Telegram", API_URL.format(token=token), payload, token=token)

    answer = json_object(response)
    if response.status_code == 200 and answer.get("ok") is True:
        return
    parameters = answer.get("parameters")
    raise service_error(
        "Telegram",
        response,
        str(answer.get("description") or "no description"),
        token=token,
        retry_after=parse_retry_after(
            parameters.get("retry_after") if isinstance(parameters, dict) else None
        ),
    )


def _escape(text: str) -> str:
    """For Telegram's HTML subset."""
    return escape(text, quote=False)
