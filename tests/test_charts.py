"""Uptime bars and response time charts: what is counted, where it is drawn, the page."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from pulsewatch.checks.charts import BAD_UPTIME, _scale, response_chart, uptime_bar
from pulsewatch.checks.history import Slot, daily_history, recent_history, uptime_percent
from pulsewatch.checks.models import CheckResult, DailyStat
from pulsewatch.core.templatetags.percent import percent
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors import views
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db

QUARTER = timedelta(minutes=15)
NOW = datetime(2026, 12, 14, 14, 7, 30, tzinfo=UTC)
# The 24-hour chart has 96 slots of 15 minutes; the last one ends at 14:15.
CHART_START = datetime(2026, 12, 13, 14, 15, tzinfo=UTC)
# Numbers in SVG attributes always have a decimal point, whatever the language.
POSITION = re.compile(r"-?\d+(\.\d+)?%?")


@pytest.fixture(autouse=True)
def clock(monkeypatch, settings):
    settings.TIME_ZONE = "UTC"
    monkeypatch.setattr(timezone, "now", lambda: NOW)


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


def add(monitor, at, ok=True, ms=100):
    return CheckResult.objects.create(
        monitor=monitor, checked_at=at, ok=ok, response_ms=ms, error_type="" if ok else "timeout"
    )


def add_incident(monitor, started_at, resolved_at=None):
    return Incident.objects.create(
        monitor=monitor,
        started_at=started_at,
        detected_at=started_at,
        last_failure_at=resolved_at or started_at,
        resolved_at=resolved_at,
        cause="timeout",
    )


def slot_start(number):
    return CHART_START + number * QUARTER


# --- What is counted -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ok_count", "total", "expected"),
    [(0, 0, None), (0, 5, 0), (2, 3, 66.66), (99_999, 100_000, 99.99), (7, 7, 100)],
)
def test_uptime_is_never_rounded_up(ok_count, total, expected):
    assert uptime_percent(ok_count, total) == expected


def test_every_day_is_counted_once(monitor, django_assert_num_queries):
    DailyStat.objects.create(
        monitor=monitor, day=date(2026, 12, 12), total=1440, ok_count=1439, avg_ms=120
    )
    add(monitor, NOW - timedelta(days=2), ok=False)  # this day has its statistic already
    add(monitor, NOW - timedelta(days=1), ms=100)  # the nightly task has not run yet
    add(monitor, NOW - timedelta(days=1), ok=False, ms=9000)
    add(monitor, NOW, ms=50)

    with django_assert_num_queries(2):
        history = daily_history([monitor.pk])[monitor.pk]

    assert len(history) == 90
    assert history[0] == Slot(datetime(2026, 9, 16, tzinfo=UTC))
    assert history[-4:] == [
        Slot(datetime(2026, 12, 11, tzinfo=UTC)),
        Slot(datetime(2026, 12, 12, tzinfo=UTC), 1440, 1439, 120),
        Slot(datetime(2026, 12, 13, tzinfo=UTC), 2, 1, 100),
        Slot(datetime(2026, 12, 14, tzinfo=UTC), 1, 1, 50),
    ]


def test_one_monitors_statistics_do_not_hide_another_ones_results(monitor, user):
    other = Monitor.objects.create(owner=user, name="Other", url="https://example.com/")
    DailyStat.objects.create(monitor=monitor, day=date(2026, 12, 13), total=10, ok_count=10)
    add(other, NOW - timedelta(days=5))

    history = daily_history([monitor.pk, other.pk])

    assert [slot.start.day for slot in history[monitor.pk] if slot.total] == [13]
    assert [slot.start.day for slot in history[other.pk] if slot.total] == [9]


def test_daily_history_without_monitors(django_assert_num_queries):
    with django_assert_num_queries(0):
        assert daily_history([]) == {}


def test_days_follow_the_configured_time_zone(monitor, settings):
    settings.TIME_ZONE = "Europe/Istanbul"  # UTC+3
    add(monitor, datetime(2026, 12, 12, 22, 30, tzinfo=UTC))  # 01:30 on the 13th there

    history = daily_history([monitor.pk])[monitor.pk]

    (day,) = [slot for slot in history if slot.total]
    assert day.start == datetime(2026, 12, 12, 21, 0, tzinfo=UTC)


def test_recent_slots_start_on_the_clock(monitor):
    add(monitor, datetime(2026, 12, 14, 13, 14, 59, tzinfo=UTC))  # just before the first slot
    add(monitor, datetime(2026, 12, 14, 13, 45, tzinfo=UTC), ms=30)
    add(monitor, datetime(2026, 12, 14, 13, 59, 59, tzinfo=UTC), ok=False, ms=9000)
    add(monitor, datetime(2026, 12, 14, 14, 0, tzinfo=UTC), ms=20)
    add(monitor, NOW, ms=10)

    assert recent_history(monitor.pk, QUARTER, 4) == [
        Slot(datetime(2026, 12, 14, 13, 15, tzinfo=UTC)),
        Slot(datetime(2026, 12, 14, 13, 30, tzinfo=UTC)),
        Slot(datetime(2026, 12, 14, 13, 45, tzinfo=UTC), 2, 1, 30),
        Slot(datetime(2026, 12, 14, 14, 0, tzinfo=UTC), 2, 2, 15),
    ]


def test_recent_slots_in_a_time_zone_with_half_an_hour(monitor, settings):
    settings.TIME_ZONE = "Asia/Kolkata"  # UTC+5:30: it is 19:37 there

    history = recent_history(monitor.pk, timedelta(hours=1), 2)

    assert history[-1].start == datetime(2026, 12, 14, 13, 30, tzinfo=UTC)


# --- Uptime bar --------------------------------------------------------------------------


def test_bar_levels_and_texts():
    day = datetime(2026, 12, 13, tzinfo=UTC)
    history = [Slot(day), Slot(day, 100, 100), Slot(day, 100, 95), Slot(day, 100, 94)]

    bar = uptime_bar(history)

    assert [(bar.level, bar.title) for bar in bar.days] == [
        ("none", "No data\nDec 13"),
        ("ok", "100%\nDec 13"),
        ("partial", "95%\nDec 13\n5 of 100 checks failed"),
        ("bad", "94%\nDec 13\n6 of 100 checks failed"),
    ]
    assert bar.uptime == 96.33
    assert bar.summary == "Uptime of the last 4 days: 96.33%"
    assert bar.failed_days == [history[3], history[2]]
    assert (bar.width, bar.days[0].left, bar.days[-1].left) == ("20.00", "2.50", "77.50")


@pytest.mark.parametrize(
    ("value", "english", "turkish"),
    [(99.95, "99.95%", "%99,95"), (98.5, "98.50%", "%98,50"), (100.0, "100%", "%100")],
)
def test_percent(value, english, turkish):
    assert percent(value) == english
    with translation.override("tr"):
        assert percent(value) == turkish
    assert percent(None) == "—"


# --- Response time chart -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("peak", "expected"),
    [
        (0, (1, 1)),
        (3, (3, 1)),
        (18, (20, 5)),
        (180, (200, 50)),
        (201, (300, 100)),
        (850, (1000, 500)),
        (2700, (3000, 1000)),
        (60_000, (60_000, 20_000)),
    ],
)
def test_axis_has_few_and_round_steps(peak, expected):
    assert _scale(peak) == expected


def test_line_positions(monitor):
    add(monitor, slot_start(0), ms=100)
    add(monitor, slot_start(1), ms=200)

    chart = response_chart(monitor, "24h")

    assert chart.lines == ("M0.52 50.00L1.56 0.00",)
    assert chart.dots == ()
    assert [(tick.position, tick.label) for tick in chart.y_ticks] == [
        ("100.00", "0"),
        ("75.00", "50"),
        ("50.00", "100"),
        ("25.00", "150"),
        ("0.00", "200"),
    ]
    assert chart.summary == "Response time: 100 to 200 ms"
    assert [point.title for point in chart.points] == [
        "100 ms\nDec 13, 2:15 p.m.",
        "200 ms\nDec 13, 2:30 p.m.",
    ]


def test_line_breaks_at_failures_and_missing_data(monitor):
    for number in (0, 1, 3, 6, 8):  # 2 is bridged, 4 and 5 are too long a gap
        add(monitor, slot_start(number))
    add(monitor, slot_start(7), ok=False, ms=None)

    chart = response_chart(monitor, "24h")

    assert [line.count("L") + 1 for line in chart.lines] == [3]
    assert [x for x, _y in chart.dots] == ["6.77", "8.85"]
    assert chart.points[4].title == "No successful check\nDec 13, 4 p.m.\n1 of 1 check failed"


def test_line_connects_the_checks_of_a_slow_monitor(monitor):
    monitor.interval_s = 3600
    for number in (0, 4, 12, 24):  # one check per hour; 12 to 24 misses two in a row
        add(monitor, slot_start(number))

    chart = response_chart(monitor, "24h")

    assert [line.count("L") + 1 for line in chart.lines] == [3]
    assert len(chart.dots) == 1


def test_outages_are_cut_to_the_chart(monitor):
    add(monitor, NOW)
    hour = timedelta(hours=1)
    add_incident(monitor, CHART_START - 48 * hour, CHART_START - 24 * hour)  # before it
    add_incident(monitor, CHART_START - 2 * hour, CHART_START + 6 * hour)
    add_incident(monitor, CHART_START + 8 * hour, CHART_START + 8 * hour + QUARTER / 15)
    add_incident(monitor, CHART_START + 12 * hour)  # still open

    chart = response_chart(monitor, "24h")

    assert [(outage.left, outage.width) for outage in chart.outages] == [
        ("0.00", "25.00"),
        ("33.33", "0.40"),  # a minute, wide enough to be seen
        ("50.00", "49.48"),  # until now, not until the end of the slot
    ]


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("24h", [(15.6, "6 p.m."), (40.6, "midnight"), (65.6, "6 a.m.")]),
        ("7d", [(5.4, "Dec 8"), (19.6, "Dec 9"), (33.9, "Dec 10")]),
        ("90d", [(17.2, "Oct 1"), (32.8, "Oct 15"), (51.7, "Nov 1")]),
    ],
)
def test_time_axis(monitor, period, expected):
    add(monitor, NOW)

    ticks = response_chart(monitor, period).x_ticks

    assert [(round(float(tick.position), 1), tick.label) for tick in ticks][:3] == expected


def test_chart_without_a_successful_check(monitor):
    add(monitor, NOW, ok=False, ms=None)

    chart = response_chart(monitor, "24h")

    assert (chart.period, chart.lines, chart.dots, chart.points) == ("24h", (), (), ())


# --- On the monitor page -----------------------------------------------------------------


def detail_url(monitor):
    return reverse("monitors:detail", args=[monitor.pk])


@pytest.mark.parametrize(
    ("query", "expected"),
    [("", "24h"), ("?period=7d", "7d"), ("?period=90d", "90d"), ("?period=1y", "24h")],
)
def test_period_of_the_chart(logged_in, monitor, query, expected):
    add(monitor, NOW)

    response = logged_in.get(detail_url(monitor) + query)

    assert response.context["chart"].period == expected
    content = response.content.decode()
    assert f'name="period" value="{expected}"' in content
    assert content.count('aria-current="true"') == 1


def test_changing_the_period_replaces_only_the_chart(logged_in, monitor):
    response = logged_in.get(
        detail_url(monitor) + "?period=7d",
        headers={"HX-Request": "true", "HX-Target": "response-chart"},
    )

    content = response.content.decode()
    assert content.count("<section") == 1
    assert 'id="response-chart"' in content
    assert "No successful checks in this period." in content


def test_check_now_keeps_the_period(logged_in, monitor, monkeypatch):
    monkeypatch.setattr(views, "run_check", lambda monitor: add(monitor, NOW))

    response = logged_in.post(
        reverse("monitors:check", args=[monitor.pk]),
        {"period": "90d"},
        headers={"HX-Request": "true"},
    )

    assert response.context["chart"].period == "90d"


def test_page_shows_both_charts(logged_in, monitor):
    add(monitor, slot_start(0), ms=100)
    add(monitor, NOW, ms=300)
    add(monitor, NOW - timedelta(days=3), ok=False)

    content = logged_in.get(detail_url(monitor)).content.decode()

    assert content.count('class="day-') == 90 + 4  # the bars and the legend
    assert "66.66%" in content
    assert f"Below {BAD_UPTIME}%" in content
    assert "Days with failed checks" in content
    assert "Response time: 100 to 300 ms" in content
    assert "js/charts.js" in content


def test_numbers_inside_svg_are_not_localized(logged_in, user, monitor):
    user.language = "tr"
    user.save()
    for number in range(5):
        add(monitor, slot_start(number * 7), ms=100 + number)
    add_incident(monitor, slot_start(50), slot_start(60))

    content = logged_in.get(detail_url(monitor)).content.decode()

    attributes = re.findall(r'\b(?:[xy][12]?|c[xy]|width|height|data-[xy])="([^"]+)"', content)
    assert len(attributes) > 300
    assert [value for value in attributes if not POSITION.fullmatch(value)] == []
    assert "8 Ara" in logged_in.get(detail_url(monitor) + "?period=7d").content.decode()
