"""Nightly roll-up and clean-up of raw check results (AGENTS.md 5.7).

For every monitor, each finished day becomes one `DailyStat` row; after that, raw rows
older than the retention period are deleted. Days are calendar days in TIME_ZONE.

The newest `DailyStat` is the watermark: a run continues from there, so days missed while
PulseWatch was off are caught up, and running twice changes nothing. A monitor's rows are
only deleted once its own roll-up has succeeded.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.db.models import Avg, Count, Max, Q
from django.utils import timezone

from pulsewatch.monitors.models import Monitor

from .models import CheckResult, DailyStat

logger = logging.getLogger(__name__)

# Small enough that no delete holds its locks for long.
DELETE_BATCH_SIZE = 5000


@dataclass(slots=True)
class RetentionReport:
    days_rolled_up: int = 0
    rows_deleted: int = 0
    failed_monitors: int = 0


def run_retention() -> RetentionReport:
    """Roll up and clean up every monitor, paused ones included."""
    today = timezone.localdate()
    cutoff = start_of_day(today - timedelta(days=settings.PULSEWATCH_RETENTION_DAYS))
    report = RetentionReport()
    for monitor_id in list(Monitor.objects.order_by("pk").values_list("pk", flat=True)):
        try:
            report.days_rolled_up += roll_up(monitor_id, today)
            report.rows_deleted += prune(monitor_id, cutoff)
        except Exception:
            # E.g. deleted meanwhile. Its rows stay and are retried the next night.
            logger.exception("Retention failed for monitor %s", monitor_id)
            report.failed_monitors += 1
    logger.info(
        "Retention: %d day(s) rolled up, %d raw result(s) deleted, %d monitor(s) failed",
        report.days_rolled_up,
        report.rows_deleted,
        report.failed_monitors,
    )
    return report


def roll_up(monitor_id: int, today: date) -> int:
    """Write a `DailyStat` for every finished day after the last one; return how many."""
    last = DailyStat.objects.filter(monitor_id=monitor_id).aggregate(last=Max("day"))["last"]
    results = CheckResult.objects.filter(monitor_id=monitor_id).order_by("checked_at")
    written = 0
    while True:
        pending = results
        if last is not None:
            pending = results.filter(checked_at__gte=start_of_day(last + timedelta(days=1)))
        # Jumps over days without any check, e.g. while the monitor was paused.
        oldest = pending.values_list("checked_at", flat=True).first()
        if oldest is None:
            return written
        day = timezone.localdate(oldest)
        if day >= today:
            return written
        stat = _summarize(monitor_id, day)
        DailyStat.objects.bulk_create([stat], ignore_conflicts=True)
        written += 1
        last = day


def prune(monitor_id: int, cutoff: datetime) -> int:
    """Delete raw results from before `cutoff` in batches; return how many."""
    old = CheckResult.objects.filter(monitor_id=monitor_id, checked_at__lt=cutoff)
    deleted = 0
    while ids := list(old.order_by("checked_at").values_list("pk", flat=True)[:DELETE_BATCH_SIZE]):
        deleted += CheckResult.objects.filter(pk__in=ids).delete()[0]
    return deleted


def _summarize(monitor_id: int, day: date) -> DailyStat:
    results = CheckResult.objects.filter(
        monitor_id=monitor_id,
        checked_at__gte=start_of_day(day),
        checked_at__lt=start_of_day(day + timedelta(days=1)),
    )
    # Response times of failed checks (timeouts, error pages) would distort the numbers.
    timed = results.filter(ok=True, response_ms__isnull=False)
    totals = results.aggregate(total=Count("id"), ok_count=Count("id", filter=Q(ok=True)))
    times = timed.aggregate(count=Count("id"), avg=Avg("response_ms"))
    p95 = None
    if times["count"]:
        # Nearest-rank percentile: works on every database, unlike percentile_cont.
        rank = (times["count"] * 95 + 99) // 100
        p95 = timed.order_by("response_ms").values_list("response_ms", flat=True)[rank - 1]
    return DailyStat(
        monitor_id=monitor_id,
        day=day,
        total=totals["total"],
        ok_count=totals["ok_count"],
        avg_ms=round(times["avg"]) if times["avg"] is not None else None,
        p95_ms=p95,
    )


def start_of_day(day: date) -> datetime:
    """Local midnight. Each day's end is computed the same way, so DST days are right."""
    return timezone.make_aware(datetime.combine(day, time.min))
