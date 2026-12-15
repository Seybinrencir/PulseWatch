"""What the API returns. Keys and codes are English and never translated (AGENTS.md 5.8).

Nothing here gives out a secret: no values of custom headers, no channel configuration.
"""

from collections import defaultdict
from datetime import datetime
from typing import Any

from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.data import settings_of
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.models import MonitorChannel, NotificationChannel

# Keys that the API returns but does not take. A client may send them back unchanged.
READ_ONLY = frozenset(
    {
        "id",
        "header_names",
        "state",
        "last_checked_at",
        "next_check_at",
        "cert_expires_at",
        "created_at",
        "updated_at",
    }
)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def channel_links() -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    """Channel IDs by monitor ID and monitor IDs by channel ID, in one query."""
    by_monitor: dict[int, list[int]] = defaultdict(list)
    by_channel: dict[int, list[int]] = defaultdict(list)
    links = MonitorChannel.objects.order_by("channel_id", "monitor_id")
    for monitor_id, channel_id in links.values_list("monitor_id", "channel_id"):
        by_monitor[monitor_id].append(channel_id)
        by_channel[channel_id].append(monitor_id)
    return by_monitor, by_channel


def monitor_json(monitor: Monitor, channels: list[int] | None = None) -> dict[str, Any]:
    if channels is None:
        links = monitor.channels.order_by("pk")  # type: ignore[attr-defined]
        channels = list(links.values_list("pk", flat=True))
    data: dict[str, Any] = {"id": monitor.pk, **settings_of(monitor)}
    if monitor.is_http:
        data["header_names"] = monitor.header_names  # the values are secrets
    data["channels"] = channels
    data["paused"] = not monitor.is_active
    data["state"] = monitor.state
    data["last_checked_at"] = iso(monitor.last_checked_at)
    data["next_check_at"] = iso(monitor.next_check_at) if monitor.is_active else None
    if monitor.type == Monitor.Type.SSL:
        data["cert_expires_at"] = iso(monitor.cert_expires_at)
    data["created_at"] = iso(monitor.created_at)
    data["updated_at"] = iso(monitor.updated_at)
    return data


def result_json(result: CheckResult) -> dict[str, Any]:
    return {
        "id": result.pk,
        "checked_at": iso(result.checked_at),
        "ok": result.ok,
        "status_code": result.status_code,
        "response_ms": result.response_ms,
        "error_type": result.error_type or None,
        "error_detail": result.error_detail or None,
    }


def incident_json(incident: Incident) -> dict[str, Any]:
    return {
        "id": incident.pk,
        "monitor": {"id": incident.monitor_id, "name": incident.monitor.name},
        "cause": incident.cause,
        "cause_detail": incident.cause_detail or None,
        "started_at": iso(incident.started_at),
        "detected_at": iso(incident.detected_at),
        "last_failure_at": iso(incident.last_failure_at),
        "resolved_at": iso(incident.resolved_at),
        "duration_s": int(incident.duration.total_seconds()),
    }


def channel_json(channel: NotificationChannel, monitors: list[int]) -> dict[str, Any]:
    """Without `config`: it holds addresses, bot tokens and webhook URLs."""
    return {
        "id": channel.pk,
        "name": channel.name,
        "kind": channel.kind,
        "language": channel.language,
        "active": channel.is_active,
        "monitors": monitors,
    }
