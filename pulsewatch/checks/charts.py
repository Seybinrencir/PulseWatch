"""The charts, as positions and texts that the templates write into inline SVG.

There is no chart library: our Content-Security-Policy forbids inline scripts and styles,
and one line and some bars do not need one. Positions are percentages of the plot area, so
a chart fits every width. They are strings because a template would localize a number
("12,5" in Turkish), which SVG does not understand.
"""

import itertools
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.functional import Promise
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from pulsewatch.core.templatetags.percent import percent
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import Monitor

from .history import HISTORY_DAYS, Slot, daily_history, recent_history, uptime_percent

# A day with less uptime than this is red instead of yellow; 5% of a day are 72 minutes.
BAD_UPTIME = 95


def _pos(value: float) -> str:
    return f"{value:.2f}"


def _day(moment: datetime) -> str:
    # Translators: a day without its year, in Django's date format: "Dec 8" or "8 Ara".
    return date_format(timezone.localtime(moment), _("M j"))


def _failed_checks(slot: Slot) -> str:
    return ngettext(
        "%(failed)d of %(total)d check failed", "%(failed)d of %(total)d checks failed", slot.total
    ) % {"failed": slot.failed, "total": slot.total}


# --- Uptime per day --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DayBar:
    left: str
    center: str
    level: str  # CSS class day-<level>: ok, partial, bad or none
    title: str


@dataclass(frozen=True, slots=True)
class UptimeBar:
    uptime: float | None
    summary: str
    width: str
    days: list[DayBar]
    failed_days: list[Slot]  # newest first


def uptime_bar(history: list[Slot]) -> UptimeBar:
    """One bar per day, from `daily_history`."""
    uptime = uptime_percent(sum(s.ok_count for s in history), sum(s.total for s in history))
    share = 100 / len(history)
    return UptimeBar(
        uptime=uptime,
        summary=_("Uptime of the last %(days)d days: %(uptime)s")
        % {"days": len(history), "uptime": percent(uptime)},
        width=_pos(share * 0.8),  # the rest is the gap to the next bar
        days=[
            DayBar(
                left=_pos(share * (number + 0.1)),
                center=_pos(share * (number + 0.5)),
                level=_level(slot),
                title=_day_title(slot),
            )
            for number, slot in enumerate(history)
        ],
        failed_days=[slot for slot in reversed(history) if slot.failed],
    )


def _level(slot: Slot) -> str:
    if slot.uptime is None:
        return "none"
    if not slot.failed:
        return "ok"
    return "partial" if slot.uptime >= BAD_UPTIME else "bad"


def _day_title(slot: Slot) -> str:
    lines = [percent(slot.uptime) if slot.total else _("No data"), _day(slot.start)]
    if slot.failed:
        lines.append(_failed_checks(slot))
    return "\n".join(lines)


# --- Response time -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Period:
    label: str | Promise
    caption: str | Promise
    count: int
    step: timedelta


DAY = timedelta(days=1)
PERIODS = {
    "24h": Period(
        gettext_lazy("24 hours"),
        gettext_lazy("Average per 15 minutes, in milliseconds"),
        count=96,
        step=timedelta(minutes=15),
    ),
    "7d": Period(
        gettext_lazy("7 days"),
        gettext_lazy("Average per hour, in milliseconds"),
        count=7 * 24,
        step=timedelta(hours=1),
    ),
    "90d": Period(
        gettext_lazy("90 days"),
        gettext_lazy("Average per day, in milliseconds"),
        count=HISTORY_DAYS,
        step=DAY,
    ),
}
DEFAULT_PERIOD = "24h"


@dataclass(frozen=True, slots=True)
class Tick:
    position: str
    label: str
    minor: bool = False  # left out on small screens


@dataclass(frozen=True, slots=True)
class Outage:
    left: str
    width: str


@dataclass(frozen=True, slots=True)
class Point:
    """One slot with checks: the tooltip and a row of the table."""

    left: str
    center: str
    height: str  # of the line at this point; empty when no check succeeded
    when: str
    slot: Slot
    title: str


@dataclass(frozen=True, slots=True)
class ResponseChart:
    period: str
    caption: str | Promise
    summary: str = ""
    width: str = ""  # of one slot
    lines: tuple[str, ...] = ()  # path data in a box of 100 x 100
    dots: tuple[tuple[str, str], ...] = ()  # single points, which a line cannot show
    y_ticks: tuple[Tick, ...] = ()
    x_ticks: tuple[Tick, ...] = ()
    outages: tuple[Outage, ...] = ()
    points: tuple[Point, ...] = ()


def response_chart(monitor: Monitor, period_key: str) -> ResponseChart:
    """The monitor's response time. `lines` and `dots` are empty without a successful check."""
    period = PERIODS[period_key]
    if period.step == DAY:
        slots = daily_history([monitor.pk], period.count)[monitor.pk]
    else:
        slots = recent_history(monitor.pk, period.step, period.count)
    times = [slot.avg_ms for slot in slots if slot.avg_ms is not None]
    if not times:
        return ResponseChart(period_key, period.caption)

    share = 100 / len(slots)
    top, step = _scale(max(times))

    def center(index: int) -> str:
        return _pos(share * (index + 0.5))

    def height(ms: int) -> str:
        return _pos(100 - ms * 100 / top)

    stretches = _stretches(slots, monitor.interval_s, period.step)
    return ResponseChart(
        period=period_key,
        caption=period.caption,
        summary=_("Response time: %(low)d to %(high)d ms")
        % {"low": min(times), "high": max(times)},
        width=_pos(share),
        lines=tuple(
            "M" + "L".join(f"{center(index)} {height(ms)}" for index, ms in stretch)
            for stretch in stretches
            if len(stretch) > 1
        ),
        dots=tuple(
            (center(index), height(ms))
            for stretch in stretches
            if len(stretch) == 1
            for index, ms in stretch
        ),
        y_ticks=tuple(Tick(height(ms), str(ms)) for ms in range(0, top + 1, step)),
        x_ticks=tuple(_x_ticks(period_key, slots, share)),
        outages=tuple(_outages(monitor, slots[0].start, slots[-1].start + period.step)),
        points=tuple(
            Point(
                left=_pos(share * index),
                center=center(index),
                height=height(slot.avg_ms) if slot.avg_ms is not None else "",
                when=_when(slot, period.step),
                slot=slot,
                title=_slot_title(slot, period.step),
            )
            for index, slot in enumerate(slots)
            if slot.total
        ),
    )


def _scale(peak: int) -> tuple[int, int]:
    """Top and step of an axis from 0 to at least `peak`, in at most 4 round steps."""
    peak = max(peak, 1)
    round_steps = (factor * 10**power for power in itertools.count() for factor in (1, 2, 5))
    step = next(step for step in round_steps if 4 * step >= peak)
    return math.ceil(peak / step) * step, step


def _stretches(slots: list[Slot], interval_s: int, step: timedelta) -> list[list[tuple[int, int]]]:
    """Split the line where checks failed or were missing for longer than usual."""
    longest_gap = max(2, math.ceil(2.5 * interval_s / step.total_seconds()))
    stretches: list[list[tuple[int, int]]] = []
    previous: int | None = None
    for index, slot in enumerate(slots):
        if slot.avg_ms is None:
            if slot.total:
                previous = None
            continue
        if previous is None or index - previous > longest_gap:
            stretches.append([])
        stretches[-1].append((index, slot.avg_ms))
        previous = index
    return stretches


def _x_ticks(period_key: str, slots: list[Slot], share: float) -> list[Tick]:
    ticks: list[Tick] = []
    for index, slot in enumerate(slots):
        start = timezone.localtime(slot.start)
        if period_key == "24h" and (start.hour % 6, start.minute) == (0, 0):
            ticks.append(Tick(_pos(share * index), date_format(start, "TIME_FORMAT")))
        elif period_key == "7d" and start.hour == 0:
            ticks.append(Tick(_pos(share * index), _day(start), minor=len(ticks) % 2 == 1))
        elif period_key == "90d" and start.day in (1, 15):
            ticks.append(Tick(_pos(share * (index + 0.5)), _day(start), minor=start.day == 15))
    return ticks


def _outages(monitor: Monitor, start: datetime, end: datetime) -> list[Outage]:
    incidents = Incident.objects.filter(
        Q(resolved_at__isnull=True) | Q(resolved_at__gt=start), monitor=monitor, started_at__lt=end
    ).order_by("started_at")
    outages = []
    for incident in incidents:
        left = max((incident.started_at - start) / (end - start), 0) * 100
        right = min(((incident.resolved_at or timezone.now()) - start) / (end - start), 1) * 100
        # Short ones would be too thin to see.
        outages.append(Outage(_pos(left), _pos(max(right - left, 0.4))))
    return outages


def _when(slot: Slot, step: timedelta) -> str:
    if step == DAY:
        return _day(slot.start)
    return f"{_day(slot.start)}, {date_format(timezone.localtime(slot.start), 'TIME_FORMAT')}"


def _slot_title(slot: Slot, step: timedelta) -> str:
    value = f"{slot.avg_ms} ms" if slot.avg_ms is not None else _("No successful check")
    lines = [value, _when(slot, step)]
    if slot.failed:
        lines.append(_failed_checks(slot))
    return "\n".join(lines)
