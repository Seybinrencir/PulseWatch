"""Prometheus metrics at /metrics (AGENTS.md 5.12).

It takes an API token like the REST API, of any role. Labels name a monitor by ID, name and
type, but never by URL or host: those can carry secrets and belong to the monitor pages.
Metric names and help texts are English, like the keys of the API.
"""

from collections.abc import Iterator
from datetime import datetime

from django.conf import settings
from django.db.models import Count, OuterRef, Subquery
from django.http import HttpRequest, HttpResponse

from pulsewatch.checks.models import CheckResult
from pulsewatch.monitors.maintenance import monitors_in_maintenance
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.models import NotificationDelivery

from .views import ApiView

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class Metrics(ApiView):
    def get(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse("".join(_lines()), content_type=CONTENT_TYPE)


def _lines() -> Iterator[str]:
    yield from _family("pulsewatch_info", "The version of PulseWatch.")
    yield _sample("pulsewatch_info", {"version": settings.PULSEWATCH_VERSION}, 1)

    latest = CheckResult.objects.filter(monitor=OuterRef("pk")).order_by("-checked_at", "-id")
    monitors = list(
        Monitor.objects.only("pk", "name", "type", "state", "last_checked_at", "cert_expires_at")
        .annotate(last_response_ms=Subquery(latest.values("response_ms")[:1]))
        .order_by("pk")
    )

    def labels(monitor: Monitor) -> dict[str, str]:
        return {"id": str(monitor.pk), "name": monitor.name, "type": monitor.type}

    yield from _family(
        "pulsewatch_monitor_up",
        "1 if the monitor is up, 0 if it is down. Missing while its state is unknown or paused.",
    )
    for monitor in monitors:
        if monitor.state in (Monitor.State.UP, Monitor.State.DOWN):
            yield _sample(
                "pulsewatch_monitor_up", labels(monitor), int(monitor.state == Monitor.State.UP)
            )

    yield from _family(
        "pulsewatch_monitor_state", "The state of the monitor: 1 for the current one."
    )
    for monitor in monitors:
        for state in Monitor.State.values:
            sample_labels = {**labels(monitor), "state": state}
            yield _sample("pulsewatch_monitor_state", sample_labels, int(monitor.state == state))

    maintenance = monitors_in_maintenance()
    yield from _family(
        "pulsewatch_monitor_maintenance",
        "1 while the monitor is in a maintenance window and not checked, else 0.",
    )
    for monitor in monitors:
        yield _sample(
            "pulsewatch_monitor_maintenance", labels(monitor), int(monitor.pk in maintenance)
        )

    yield from _family(
        "pulsewatch_monitor_response_seconds", "The response time of the last check."
    )
    for monitor in monitors:
        response_ms = monitor.last_response_ms  # type: ignore[attr-defined]
        if response_ms is not None:
            yield _sample(
                "pulsewatch_monitor_response_seconds", labels(monitor), response_ms / 1000
            )

    yield from _family(
        "pulsewatch_monitor_last_check_timestamp_seconds", "When the monitor was last checked."
    )
    for monitor in monitors:
        if monitor.last_checked_at is not None:
            yield _sample(
                "pulsewatch_monitor_last_check_timestamp_seconds",
                labels(monitor),
                _timestamp(monitor.last_checked_at),
            )

    yield from _family(
        "pulsewatch_monitor_cert_expiry_timestamp_seconds",
        "When the certificate of an SSL monitor expires, as seen by its last check.",
    )
    for monitor in monitors:
        if monitor.type == Monitor.Type.SSL and monitor.cert_expires_at is not None:
            yield _sample(
                "pulsewatch_monitor_cert_expiry_timestamp_seconds",
                labels(monitor),
                _timestamp(monitor.cert_expires_at),
            )

    rows = NotificationDelivery.objects.order_by().values("status").annotate(count=Count("id"))
    counts = {row["status"]: row["count"] for row in rows}
    yield from _family("pulsewatch_notification_deliveries", "Notifications by delivery status.")
    for status in NotificationDelivery.Status.values:
        yield _sample(
            "pulsewatch_notification_deliveries", {"status": status}, counts.get(status, 0)
        )


def _family(name: str, help_text: str) -> Iterator[str]:
    yield f"# HELP {name} {help_text}\n"
    yield f"# TYPE {name} gauge\n"


def _sample(name: str, labels: dict[str, str], value: float) -> str:
    pairs = ",".join(f'{key}="{_escape(text)}"' for key, text in labels.items())
    return f"{name}{{{pairs}}} {value}\n"


def _escape(text: str) -> str:
    """Label values may hold anything, but backslashes, quotes and newlines are escaped."""
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _timestamp(value: datetime) -> float:
    return value.timestamp()
