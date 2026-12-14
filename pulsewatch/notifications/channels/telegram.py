"""Telegram channel: one Bot API `sendMessage` call.

The request URL contains the bot token, so it must never reach a log line or an error.
Netguard's error details only name the host, and httpx's request log is off (LOGGING).
"""

import json
from html import escape
from typing import Any

from pulsewatch.engine.netguard import FetchError, FetchResult

from ..messages import Message
from ..models import NotificationChannel
from .base import SendError, parse_retry_after, post_json

API_URL = "https://api.telegram.org/bot{token}/sendMessage"
ICONS = {"down": "🔴", "up": "🟢", "test": "🔔"}
# Bad request (wrong chat), bad token, bot blocked or removed, malformed token.
PERMANENT_STATUSES = frozenset({400, 401, 403, 404})


def send(channel: NotificationChannel, message: Message) -> None:
    token, chat_id = channel.config.get("bot_token"), channel.config.get("chat_id")
    if not token or not chat_id:
        raise SendError("the channel has no bot token or chat ID", permanent=True)
    body = json.dumps(
        {
            "chat_id": chat_id,
            "text": render(message),
            "parse_mode": "HTML",
            # Otherwise Telegram's servers fetch the monitored URL for a preview.
            "link_preview_options": {"is_disabled": True},
        },
        ensure_ascii=False,
    ).encode()

    try:
        response = post_json(API_URL.format(token=token), body)
    except FetchError as exc:
        raise SendError(f"could not reach Telegram: {_redact(exc.detail, token)}") from None

    status = response.status_code
    answer = _answer(response)
    if status == 200 and answer.get("ok") is True:
        return
    description = _redact(str(answer.get("description") or "no description"), token)
    parameters = answer.get("parameters")
    raise SendError(
        f"Telegram answered with {status}: {description}",
        permanent=status in PERMANENT_STATUSES,
        retry_after=parse_retry_after(
            parameters.get("retry_after") if isinstance(parameters, dict) else None
        ),
    )


def render(message: Message) -> str:
    """Telegram's HTML subset. Everything that is not our own markup is escaped."""
    parts = [f"{ICONS.get(message.event, '')} <b>{_escape(message.title)}</b>".strip()]
    if message.target:
        parts.append(_escape(message.target))
    parts += [f"{_escape(label)}: {_escape(value)}" for label, value in message.lines]
    return "\n".join(parts)


def _redact(text: str, token: str) -> str:
    """Second line of defence: neither text should contain the token in the first place."""
    return text.replace(token, "***")


def _escape(text: str) -> str:
    return escape(text, quote=False)


def _answer(response: FetchResult) -> dict[str, Any]:
    try:
        answer = json.loads(response.body)
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}
