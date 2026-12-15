"""Pick the monitors that are due and hand them to the workers (AGENTS.md 5.2).

`Monitor.next_check_at` is the single source of truth. Each run selects due monitors with
`FOR UPDATE SKIP LOCKED`, so two dispatchers running at once never pick the same monitor,
moves their `next_check_at` one interval ahead and enqueues their checks only after the
transaction has committed.

Monitors in a maintenance window are left out. They stay due, so their first check runs as
soon as the window has ended.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from pulsewatch.monitors.maintenance import monitors_in_maintenance
from pulsewatch.monitors.models import Monitor

logger = logging.getLogger(__name__)

# enqueue(monitor_id, dispatched_at)
Enqueue = Callable[[int, datetime], object]


def dispatch_due(enqueue: Enqueue, *, limit: int | None = None) -> int:
    """Schedule the next check of every due monitor; return how many were dispatched."""
    limit = limit or settings.DISPATCH_BATCH_SIZE
    with transaction.atomic():
        now = timezone.now()
        due = list(
            Monitor.objects.select_for_update(skip_locked=True)
            .filter(is_active=True, next_check_at__lte=now)
            .exclude(pk__in=monitors_in_maintenance(now))
            .order_by("next_check_at")
            .only("id", "interval_s", "next_check_at")[:limit]
        )
        for monitor in due:
            monitor.next_check_at = now + timedelta(seconds=monitor.interval_s)
            # robust: a broker error for one monitor must not stop the others; that
            # monitor is simply checked again one interval later.
            transaction.on_commit(_sender(enqueue, monitor.pk, now), robust=True)
        Monitor.objects.bulk_update(due, ["next_check_at"])

    if due:
        logger.debug("Dispatched %d due monitor(s)", len(due))
    if len(due) == limit:
        logger.warning(
            "Dispatcher hit its batch limit of %d; checks are falling behind schedule", limit
        )
    return len(due)


def _sender(enqueue: Enqueue, monitor_id: int, dispatched_at: datetime) -> Callable[[], None]:
    # A real function, not functools.partial: Django logs a robust callback's
    # __qualname__ when it fails, which partial objects lack.
    def send_check() -> None:
        enqueue(monitor_id, dispatched_at)

    return send_check
