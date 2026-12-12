"""Nightly roll-up and clean-up of raw results (AGENTS.md 5.7)."""

from datetime import UTC, date, datetime, timedelta

import pytest
import time_machine
from django.conf import settings as django_settings

from pulsewatch.checks import retention, tasks
from pulsewatch.checks.models import CheckResult, DailyStat
from pulsewatch.checks.retention import run_retention
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db

# The nightly run: 00:15 on 12 December.
NIGHT = datetime(2026, 12, 12, 0, 15, tzinfo=UTC)
YESTERDAY = date(2026, 12, 11)


@pytest.fixture(autouse=True)
def clock():
    with time_machine.travel(NIGHT, tick=False) as clock:
        yield clock


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


def add(monitor, at, ok=True, ms=100):
    return CheckResult.objects.create(
        monitor=monitor,
        checked_at=at,
        ok=ok,
        response_ms=ms,
        error_type="" if ok else "status",
    )


def days_ago(days, hour=12):
    return NIGHT.replace(hour=hour, minute=0) - timedelta(days=days)


def stats(monitor):
    return list(DailyStat.objects.filter(monitor=monitor).order_by("day"))


def test_yesterday_becomes_one_row(monitor):
    for number in range(1, 21):
        add(monitor, days_ago(1) + timedelta(minutes=number), ms=number * 10)
    add(monitor, days_ago(1, hour=20), ok=False, ms=9000)
    add(monitor, days_ago(1, hour=21), ok=False, ms=None)

    report = run_retention()

    (stat,) = stats(monitor)
    assert stat.day == YESTERDAY
    assert (stat.total, stat.ok_count) == (22, 20)
    assert stat.avg_ms == 105  # failed checks do not count
    assert stat.p95_ms == 190  # the 19th of 20
    assert (report.days_rolled_up, report.rows_deleted, report.failed_monitors) == (1, 0, 0)
    assert CheckResult.objects.count() == 22  # still inside the retention period


def test_a_day_without_a_successful_check(monitor):
    add(monitor, days_ago(1), ok=False, ms=None)

    run_retention()

    (stat,) = stats(monitor)
    assert (stat.total, stat.ok_count, stat.avg_ms, stat.p95_ms) == (1, 0, None, None)


def test_today_is_left_alone(monitor):
    add(monitor, NIGHT - timedelta(minutes=5))

    run_retention()

    assert stats(monitor) == []


def test_missed_nights_are_caught_up(monitor):
    for days in (9, 8, 3, 1):  # nothing ran on the days in between
        add(monitor, days_ago(days))

    assert run_retention().days_rolled_up == 4

    assert [stat.day.day for stat in stats(monitor)] == [3, 4, 9, 11]


def test_running_again_changes_nothing(monitor, clock):
    add(monitor, days_ago(1))
    add(monitor, days_ago(40))
    run_retention()
    before = list(DailyStat.objects.values())

    report = run_retention()

    assert (report.days_rolled_up, report.rows_deleted) == (0, 0)
    assert list(DailyStat.objects.values()) == before


def test_the_next_night_continues(monitor, clock):
    add(monitor, days_ago(1))
    run_retention()
    add(monitor, NIGHT + timedelta(hours=5))
    clock.shift(timedelta(days=1))

    assert run_retention().days_rolled_up == 1

    assert [stat.day.day for stat in stats(monitor)] == [11, 12]


def test_old_rows_are_deleted_after_they_are_rolled_up(monitor, monkeypatch):
    monkeypatch.setattr(retention, "DELETE_BATCH_SIZE", 2)
    for minute in range(5):
        add(monitor, days_ago(31) + timedelta(minutes=minute))
    first_kept = add(monitor, datetime(2026, 11, 12, 0, 0, tzinfo=UTC))
    add(monitor, datetime(2026, 11, 11, 23, 59, 59, tzinfo=UTC))

    report = run_retention()

    assert report.rows_deleted == 6
    assert list(CheckResult.objects.all()) == [first_kept]
    assert [(stat.day, stat.total) for stat in stats(monitor)] == [
        (date(2026, 11, 11), 6),
        (date(2026, 11, 12), 1),
    ]


def test_retention_period_is_configurable(monitor, settings):
    settings.PULSEWATCH_RETENTION_DAYS = 7
    add(monitor, days_ago(8))
    add(monitor, days_ago(7))

    assert run_retention().rows_deleted == 1


def test_days_follow_the_configured_time_zone(monitor, settings):
    settings.TIME_ZONE = "Europe/Istanbul"  # UTC+3: it is 03:15 on the 12th there
    add(monitor, datetime(2026, 12, 10, 20, 59, tzinfo=UTC))  # 23:59 on the 10th
    add(monitor, datetime(2026, 12, 10, 21, 0, tzinfo=UTC))  # 00:00 on the 11th
    add(monitor, datetime(2026, 12, 11, 21, 0, tzinfo=UTC))  # 00:00 on the 12th: today

    run_retention()

    assert [(stat.day.day, stat.total) for stat in stats(monitor)] == [(10, 1), (11, 1)]


def test_one_broken_monitor_does_not_stop_the_others(monitor, user, monkeypatch, caplog):
    healthy = Monitor.objects.create(owner=user, name="Other", url="https://example.org/")
    for each in (monitor, healthy):
        add(each, days_ago(40))
    real = retention._summarize

    def summarize(monitor_id, day):
        if monitor_id == monitor.pk:
            raise RuntimeError("boom")
        return real(monitor_id, day)

    monkeypatch.setattr(retention, "_summarize", summarize)

    report = run_retention()

    assert (report.days_rolled_up, report.rows_deleted, report.failed_monitors) == (1, 1, 1)
    # Nothing is lost: the broken monitor's rows wait for the next night.
    assert CheckResult.objects.get().monitor == monitor
    assert "Retention failed for monitor" in caplog.text


def test_paused_monitors_are_cleaned_up_too(monitor):
    Monitor.objects.filter(pk=monitor.pk).update(is_active=False, state=Monitor.State.PAUSED)
    add(monitor, days_ago(40))

    assert run_retention().rows_deleted == 1


def test_stats_are_deleted_with_the_monitor(monitor):
    add(monitor, days_ago(1))
    run_retention()

    monitor.delete()

    assert not DailyStat.objects.exists()


def test_nightly_task(monitor):
    entry = django_settings.CELERY_BEAT_SCHEDULE["nightly-retention"]
    assert entry["task"] == tasks.nightly_retention.name
    assert (entry["schedule"].hour, entry["schedule"].minute) == ({0}, {15})
    assert tasks.nightly_retention.acks_late is True

    add(monitor, days_ago(40))
    tasks.nightly_retention()

    assert not CheckResult.objects.exists()
