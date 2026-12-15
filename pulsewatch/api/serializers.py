"""What the API returns. Keys and codes are English and never translated (AGENTS.md 5.8).

Nothing here gives out a secret: no values of custom headers, no channel configuration.
"""

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from django.utils import timezone

from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.data import settings_of
from pulsewatch.monitors.maintenance import in_maintenance, next_period
from pulsewatch.monitors.models import WEEKDAYS, MaintenanceWindow, Monitor
from pulsewatch.notifications.models import MonitorChannel, NotificationChannel

# Keys that the API returns but does not take. A client may send them back unchanged.
READ_ONLY = frozenset(
    {
        "id",
        "header_names",
        "state",
        "in_maintenance",
        "last_checked_at",
        "next_check_at",
        "cert_expires_at",
        "created_at",
        "updated_at",
    }
)


def iso(value: datetime | None) -> str | None:
    """Always in UTC, also a time that came in with another offset."""
    return value.astimezone(UTC).isoformat() if value is not None else None


def channel_links() -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    """Channel IDs by monitor ID and monitor IDs by channel ID, in one query."""
    by_monitor: dict[int, list[int]] = defaultdict(list)
    by_channel: dict[int, list[int]] = defaultdict(list)
    links = MonitorChannel.objects.order_by("channel_id", "monitor_id")
    for monitor_id, channel_id in links.values_list("monitor_id", "channel_id"):
        by_monitor[monitor_id].append(channel_id)
        by_channel[channel_id].append(monitor_id)
    return by_monitor, by_channel


def monitor_json(
    monitor: Monitor, channels: list[int] | None = None, maintenance: bool | None = None
) -> dict[str, Any]:
    """`channels` and `maintenance` are looked up when they are not given."""
    if channels is None:
        links = monitor.channels.order_by("pk")  # type: ignore[attr-defined]
        channels = list(links.values_list("pk", flat=True))
    if maintenance is None:
        maintenance = in_maintenance(monitor.pk)
    data: dict[str, Any] = {"id": monitor.pk, **settings_of(monitor)}
    if monitor.is_http:
        data["header_names"] = monitor.header_names  # the values are secrets
    data["channels"] = channels
    data["paused"] = not monitor.is_active
    data["state"] = monitor.state
    data["in_maintenance"] = maintenance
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


# Keys of a maintenance window that the API returns but does not take.
WINDOW_READ_ONLY = frozenset(
    {"id", "time_zone", "active", "next_period", "created_at", "updated_at"}
)


def window_links() -> dict[int, list[int]]:
    """Monitor IDs by maintenance window ID, in one query."""
    by_window: dict[int, list[int]] = defaultdict(list)
    links = MaintenanceWindow.monitors.through.objects.order_by(
        "maintenancewindow_id", "monitor_id"
    )
    for window_id, monitor_id in links.values_list("maintenancewindow_id", "monitor_id"):
        by_window[window_id].append(monitor_id)
    return by_window


def window_json(
    window: MaintenanceWindow, monitors: list[int] | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """The times that its kind uses. `next_period` is the time that runs now or comes next,
    None once the window is over. `monitors` is looked up when it is not given."""
    if monitors is None:
        monitors = list(window.monitors.order_by("pk").values_list("pk", flat=True))
    now = now or timezone.now()
    data: dict[str, Any] = {"id": window.pk, "title": window.title, "repeat": window.repeat}
    if window.repeat == MaintenanceWindow.Repeat.ONCE:
        data["starts_at"] = iso(window.starts_at)
        data["ends_at"] = iso(window.ends_at)
    else:
        data["weekdays"] = [WEEKDAYS[number] for number in window.weekday_numbers]
        data["start_time"] = window.start_time.strftime("%H:%M") if window.start_time else None
        data["end_time"] = window.end_time.strftime("%H:%M") if window.end_time else None
        data["time_zone"] = timezone.get_default_timezone_name()
    data["monitors"] = monitors
    period = next_period(window, now)
    data["active"] = period is not None and period.is_active(now)
    data["next_period"] = (
        {"starts_at": iso(period.starts_at), "ends_at": iso(period.ends_at)} if period else None
    )
    data["created_at"] = iso(window.created_at)
    data["updated_at"] = iso(window.updated_at)
    return data
