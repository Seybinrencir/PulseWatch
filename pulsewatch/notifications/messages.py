"""Build the content of a notification, independent of the channel that sends it.

Call these functions inside `translation.override(channel.language)`: titles and labels
are translated here, while `Message.event` and the keys and codes in `Message.data` always
stay English (AGENTS.md 5.8).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.timesince import timesince
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from .models import NotificationChannel, NotificationDelivery

# Monitor URLs can be 2048 characters long; Telegram accepts 4096 for the whole message.
MAX_SHOWN_TARGET_LENGTH = 300


@dataclass(frozen=True, slots=True)
class Message:
    event: str  # "down", "up" or "test"
    title: str
    target: str  # URL or host:port, shortened for display; empty for test messages
    lines: tuple[tuple[str, str], ...]  # (label, value)
    data: dict[str, Any]  # machine-readable part, sent by webhooks

    def text(self) -> str:
        parts = [self.title]
        if self.target:
            parts.append(self.target)
        parts += [f"{label}: {value}" for label, value in self.lines]
        return "\n".join(parts)


def delivery_message(delivery: NotificationDelivery) -> Message:
    """The "down" or "up" message for one outbox row."""
    incident = delivery.incident
    monitor = incident.monitor
    name = _one_line(monitor.name)
    address: dict[str, str | int | None]
    if monitor.is_http:
        target = _without_credentials(monitor.url)
        address = {"url": target, "host": None, "port": None}
    else:
        target = monitor.target
        # A DNS monitor has no port; one that was a TCP monitor before may still hold one.
        port = monitor.port if monitor.type != monitor.Type.DNS else None
        address = {"url": None, "host": monitor.host, "port": port}

    cause = str(incident.get_cause_display())
    if incident.cause_detail:
        cause = f"{cause} ({incident.cause_detail})"

    if delivery.event == NotificationDelivery.Event.UP:
        title = _("UP: %(name)s") % {"name": name}
        lines = [(_("Downtime"), format_duration(incident.duration))]
        if incident.resolved_at is not None:
            lines.append((_("Recovered"), _format_time(incident.resolved_at)))
        lines.append((_("Cause"), cause))
    else:
        title = _("DOWN: %(name)s") % {"name": name}
        lines = [
            (_("Cause"), cause),
            (_("Down since"), _format_time(incident.started_at)),
        ]

    resolved_at = incident.resolved_at
    return Message(
        event=delivery.event,
        title=title,
        target=_shorten(target),
        lines=tuple(lines),
        data={
            # The same for every retry, so a receiver can drop duplicates.
            "delivery_id": delivery.pk,
            "monitor": {"id": monitor.pk, "name": name, "type": monitor.type, **address},
            "incident": {
                "id": incident.pk,
                "started_at": incident.started_at.isoformat(),
                "resolved_at": resolved_at.isoformat() if resolved_at else None,
                "duration_s": int(incident.duration.total_seconds()) if resolved_at else None,
                "cause": incident.cause,
                "cause_detail": incident.cause_detail,
            },
        },
    )


def preview_message(channel: NotificationChannel) -> Message:
    """What "Send test notification" sends."""
    return Message(
        event="test",
        title=_("PulseWatch test notification"),
        target="",
        lines=(
            (_("Channel"), _one_line(channel.name)),
            (_("Result"), _("This channel works. You will be notified here.")),
        ),
        data={"delivery_id": None, "monitor": None, "incident": None},
    )


def format_duration(duration: timedelta) -> str:
    seconds = max(int(duration.total_seconds()), 0)
    if seconds < 60:
        return ngettext("%(count)d second", "%(count)d seconds", seconds) % {"count": seconds}
    end = timezone.now()
    # timesince joins numbers and units with non-breaking spaces; plain text needs none.
    return timesince(end - timedelta(seconds=seconds), end).replace("\xa0", " ")


def _format_time(value: datetime) -> str:
    local = timezone.localtime(value)
    return f"{date_format(local, 'SHORT_DATETIME_FORMAT')} ({local.tzname()})"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _without_credentials(url: str) -> str:
    """Drop "user:password@": notifications leave the server, the password must not."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def _shorten(target: str) -> str:
    if len(target) <= MAX_SHOWN_TARGET_LENGTH:
        return target
    return target[: MAX_SHOWN_TARGET_LENGTH - 1] + "…"
