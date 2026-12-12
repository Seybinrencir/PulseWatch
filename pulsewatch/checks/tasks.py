"""Celery tasks: the periodic dispatcher, one check per due monitor, nightly retention."""

import logging
from datetime import UTC, datetime

from celery import shared_task

from pulsewatch.monitors.models import MAX_TIMEOUT_S, Monitor

from . import services
from .dispatcher import dispatch_due
from .retention import run_retention

logger = logging.getLogger(__name__)


@shared_task(acks_late=True)
def dispatch_due_checks() -> int:
    """Run by beat every DISPATCH_INTERVAL_S seconds."""
    return dispatch_due(_enqueue_check)


def _enqueue_check(monitor_id: int, dispatched_at: datetime) -> None:
    # A float timestamp survives the JSON serializer unchanged.
    run_check.delay(monitor_id, dispatched_at.timestamp())


@shared_task(
    acks_late=True,
    # The engine bounds a check by its timeout (at most MAX_TIMEOUT_S); these are a
    # safety net for a worker stuck elsewhere.
    soft_time_limit=MAX_TIMEOUT_S + 30,
    time_limit=MAX_TIMEOUT_S + 45,
)
def run_check(monitor_id: int, dispatched_at: float | None = None) -> None:
    """Check one monitor. Idempotent: a redelivered task finds it already checked."""
    monitor = Monitor.objects.filter(pk=monitor_id, is_active=True).first()
    if monitor is None:
        return  # deleted or paused after it was dispatched
    since = datetime.fromtimestamp(dispatched_at, tz=UTC) if dispatched_at is not None else None
    if since is not None and monitor.last_checked_at and monitor.last_checked_at >= since:
        return  # cheap pre-check; run_check repeats it under the row lock
    try:
        services.run_check(monitor, dispatched_at=since)
    except services.UnsupportedMonitorType:
        logger.warning(
            "Monitor %s has type %r, which cannot be checked yet", monitor.pk, monitor.type
        )


# Stays below Redis's one-hour visibility timeout, after which the task would be delivered
# a second time. A run that is cut off continues the next night.
@shared_task(acks_late=True, time_limit=50 * 60)
def nightly_retention() -> None:
    """Run by beat once a night: roll up finished days, delete old raw results."""
    run_retention()
