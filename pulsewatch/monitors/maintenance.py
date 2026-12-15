"""When monitors are in maintenance (AGENTS.md 5.13).

During a maintenance window its monitors are not checked: the dispatcher leaves them out,
and the result of "Check now" is stored without changing their state. So no incident is
opened, no notification is sent, and the time does not count against the uptime. Everything
that needs to know whether a monitor is in maintenance asks this module.

A weekly window is in TIME_ZONE. Its days are the days on which it starts: an end time
before the start time is on the next day.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db.models import Q, QuerySet
from django.utils import timezone

from .models import MaintenanceWindow, Monitor, format_span

# How far ahead the status pages look for maintenance to announce.
UPCOMING = timedelta(days=7)
# Every weekly window has a time in this stretch from any moment on.
_WEEK = timedelta(days=8)

_ONCE = MaintenanceWindow.Repeat.ONCE
_WEEKLY = MaintenanceWindow.Repeat.WEEKLY


@dataclass(frozen=True, slots=True)
class Period:
    """One time that a window is in effect, from `starts_at` until before `ends_at`."""

    window: MaintenanceWindow
    starts_at: datetime
    ends_at: datetime

    def is_active(self, now: datetime) -> bool:
        return self.starts_at <= now < self.ends_at

    @property
    def span(self) -> str:
        return format_span(self.starts_at, self.ends_at)


def periods(window: MaintenanceWindow, start: datetime, end: datetime) -> list[Period]:
    """The times when `window` is in effect that overlap [start, end), oldest first."""
    if window.repeat == _ONCE:
        if window.starts_at is None or window.ends_at is None:
            return []
        if window.starts_at < end and window.ends_at > start:
            return [Period(window, window.starts_at, window.ends_at)]
        return []
    if window.start_time is None or window.end_time is None:
        return []
    days = set(window.weekday_numbers)
    overnight = window.end_time <= window.start_time
    zone = timezone.get_default_timezone()
    found = []
    day = timezone.localdate(start, zone) - timedelta(days=1)  # it may still run from yesterday
    while day <= timezone.localdate(end, zone):
        if day.weekday() in days:
            starts_at = _at(day, window.start_time)
            ends_at = _at(day + timedelta(days=1) if overnight else day, window.end_time)
            if starts_at < end and ends_at > start:
                found.append(Period(window, starts_at, ends_at))
        day += timedelta(days=1)
    return found


def _at(day: date, moment: time) -> datetime:
    """`moment` on `day` in TIME_ZONE. A time that a clock change skips or repeats gets the
    UTC offset from before the change."""
    return timezone.make_aware(datetime.combine(day, moment), timezone.get_default_timezone())


def current_period(window: MaintenanceWindow, now: datetime) -> Period | None:
    """The time of `window` that is running at `now`, if any."""
    found = periods(window, now, now + timedelta(microseconds=1))
    return found[0] if found else None


def next_period(window: MaintenanceWindow, now: datetime) -> Period | None:
    """The time of `window` that is running at `now`, or else its next one; None once a
    window that happens once is over."""
    if window.repeat == _ONCE:
        if window.starts_at and window.ends_at and window.ends_at > now:
            return Period(window, window.starts_at, window.ends_at)
        return None
    found = periods(window, now, now + _WEEK)
    return found[0] if found else None


def _candidates(now: datetime) -> QuerySet[MaintenanceWindow]:
    """The windows that may be in effect at `now`; the weekly ones are checked in Python."""
    return MaintenanceWindow.objects.filter(
        Q(repeat=_ONCE, starts_at__lte=now, ends_at__gt=now) | Q(repeat=_WEEKLY)
    )


def active_periods(
    now: datetime | None = None, *, monitor_ids: Iterable[int] | None = None
) -> list[Period]:
    """The windows in effect at `now`, of the given monitors or of all, ending first."""
    now = now or timezone.now()
    windows = _candidates(now)
    if monitor_ids is not None:
        windows = windows.filter(monitors__in=list(monitor_ids)).distinct()
    found = [period for window in windows if (period := current_period(window, now))]
    return sorted(found, key=lambda period: (period.ends_at, period.window.pk))


def monitors_of(found: Iterable[Period]) -> set[int]:
    """The IDs of the monitors of the windows of these periods."""
    windows = {period.window.pk for period in found}
    if not windows:
        return set()
    links = MaintenanceWindow.monitors.through.objects.filter(maintenancewindow_id__in=windows)
    return set(links.values_list("monitor_id", flat=True))


def monitors_in_maintenance(now: datetime | None = None) -> set[int]:
    """The IDs of the monitors that are in maintenance at `now`."""
    return monitors_of(active_periods(now))


def in_maintenance(monitor_id: int, now: datetime | None = None) -> bool:
    return bool(active_periods(now, monitor_ids=[monitor_id]))


def maintenance_end(monitor_id: int, now: datetime | None = None) -> datetime | None:
    """Until when the monitor is in maintenance; None if it is not."""
    found = active_periods(now, monitor_ids=[monitor_id])
    return max(period.ends_at for period in found) if found else None


def upcoming(
    windows: Iterable[MaintenanceWindow],
    now: datetime | None = None,
    *,
    within: timedelta | None = UPCOMING,
) -> list[Period]:
    """The current or next time of each window, soonest first.

    With `within`, only those that run now or start within that time; a window that is over
    is left out.
    """
    now = now or timezone.now()
    found = []
    for window in windows:
        period = next_period(window, now)
        if period is not None and (within is None or period.starts_at < now + within):
            found.append(period)
    return sorted(found, key=lambda period: (period.starts_at, period.window.pk))


def of_monitors(
    monitors: Sequence[Monitor], now: datetime | None = None, *, within: timedelta = UPCOMING
) -> list[tuple[Period, list[Monitor]]]:
    """The current and coming maintenance of these monitors, each with the ones of them that
    it affects, in one query. Marks the monitors that are in maintenance now.

    For status pages: a window may affect other monitors too, which must not be named there.
    """
    now = now or timezone.now()
    by_id = {monitor.pk: monitor for monitor in monitors}
    links = MaintenanceWindow.monitors.through.objects.filter(monitor_id__in=by_id).select_related(
        "maintenancewindow"
    )
    windows: dict[int, MaintenanceWindow] = {}
    affected: dict[int, set[int]] = {}
    for link in links:
        windows[link.maintenancewindow_id] = link.maintenancewindow
        affected.setdefault(link.maintenancewindow_id, set()).add(link.monitor_id)
    found = []
    for period in upcoming(windows.values(), now, within=within):
        ids = affected[period.window.pk]
        if period.is_active(now):
            for monitor_id in ids:
                by_id[monitor_id].in_maintenance = True
        found.append((period, [monitor for monitor in monitors if monitor.pk in ids]))
    return found
