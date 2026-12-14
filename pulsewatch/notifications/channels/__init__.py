"""One module per channel kind, each with a `send(channel, message)` function.

`send` returns when the message was accepted and raises `SendError` otherwise. It runs
inside `translation.override(channel.language)`.
"""

from collections.abc import Callable

from ..messages import Message
from ..models import NotificationChannel
from . import discord, email, slack, telegram, webhook
from .base import SendError

__all__ = ["SENDERS", "SendError"]

SENDERS: dict[str, Callable[[NotificationChannel, Message], None]] = {
    NotificationChannel.Kind.EMAIL: email.send,
    NotificationChannel.Kind.WEBHOOK: webhook.send,
    NotificationChannel.Kind.TELEGRAM: telegram.send,
    NotificationChannel.Kind.DISCORD: discord.send,
    NotificationChannel.Kind.SLACK: slack.send,
}
