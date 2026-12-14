"""Past checks, summed up for the charts and the status pages.

Finished days come from `DailyStat`. Days after a monitor's newest statistic (today, and
yesterday until the nightly roll-up) are counted from the raw results, so every day is
counted exactly once. Days are calendar days in TIME_ZONE.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from django.db.models import Avg, Count, FloatField, Func, Q
from django.db.models.functions import Floor, TruncDate
from django.utils import timezone

from .models import CheckResult, DailyStat
from .retention import start_of_day

HISTORY_DAYS = 90

# The database sums up the raw results: a week can have 20,000 of them.
_SUMS = {
    "total": Count("id"),
    "ok_count": Count("id", filter=Q(ok=True)),
    "avg_ms": Avg("response_ms", filter=Q(ok=True)),
}


@dataclass(frozen=True, slots=True)
class Slot:
    """The checks in one stretch of time, such as a day. `total` is 0 without any."""

    start: datetime
    total: int = 0
    ok_count: int = 0
    avg_ms: int | None = None  # successful checks only

    @property
    def failed(self) -> int:
        return self.total - self.ok_count

    @property
    def uptime(self) -> float | None:
        return uptime_percent(self.ok_count, self.total)


def uptime_percent(ok_count: int, total: int) -> float | None:
    """Share of successful checks. Rounded down: 100 means that not one check failed."""
    return ok_count * 10_000 // total / 100 if total else None


def daily_history(monitor_ids: Iterable[int], days: int = HISTORY_DAYS) -> dict[int, list[Slot]]:
    """One slot per day for each monitor, oldest first, ending today. Takes two queries."""
    today = timezone.localdate()
    first = today - timedelta(days=days - 1)
    found: dict[int, dict[date, Slot]] = {pk: {} for pk in monitor_ids}
    if not found:
        return {}

    stats = DailyStat.objects.filter(monitor_id__in=found, day__gte=first).order_by()
    for pk, day, total, ok_count, avg_ms in stats.values_list(
        "monitor_id", "day", "total", "ok_count", "avg_ms"
    ):
        found[pk][day] = Slot(start_of_day(day), total, ok_count, avg_ms)

    not_rolled_up = Q()
    for pk, by_day in found.items():
        since = max(by_day) + timedelta(days=1) if by_day else first
        not_rolled_up |= Q(monitor_id=pk, checked_at__gte=start_of_day(since))
    raw = (
        CheckResult.objects.filter(not_rolled_up)
        .annotate(day=TruncDate("checked_at"))
        .values("monitor_id", "day")
        .annotate(**_SUMS)
        .order_by()
    )
    for row in raw:
        found[row["monitor_id"]][row["day"]] = _slot(start_of_day(row["day"]), row)

    calendar = [first + timedelta(days=number) for number in range(days)]
    return {
        pk: [by_day.get(day) or Slot(start_of_day(day)) for day in calendar]
        for pk, by_day in found.items()
    }


def recent_history(monitor_id: int, step: timedelta, count: int) -> list[Slot]:
    """The last `count` slots of `step` (an hour or a part of it), from the raw results.

    Slots start on the clock, e.g. at 14:15. The last one is still running.
    """
    now = timezone.now()
    hour = timezone.localtime(now).replace(minute=0, second=0, microsecond=0).astimezone(UTC)
    end = hour + step * ((now - hour) // step + 1)
    start = end - step * count

    slots = [Slot(start + step * number) for number in range(count)]
    raw = (
        CheckResult.objects.filter(monitor_id=monitor_id, checked_at__gte=start, checked_at__lt=end)
        .annotate(number=Floor((_Epoch("checked_at") - start.timestamp()) / step.total_seconds()))
        .values("number")
        .annotate(**_SUMS)
        .order_by()
    )
    for row in raw:
        number = int(row["number"])
        slots[number] = _slot(slots[number].start, row)
    return slots


class _Epoch(Func):
    """A point in time as seconds since 1970."""

    template = "EXTRACT(EPOCH FROM %(expressions)s)"
    output_field = FloatField()

    def as_sqlite(self, compiler: Any, connection: Any, **extra: Any) -> Any:
        template = "CAST(strftime('%%%%s', %(expressions)s) AS REAL)"
        return self.as_sql(compiler, connection, template=template, **extra)


def _slot(start: datetime, row: Mapping[str, Any]) -> Slot:
    avg_ms = round(row["avg_ms"]) if row["avg_ms"] is not None else None
    return Slot(start, row["total"], row["ok_count"], avg_ms)
