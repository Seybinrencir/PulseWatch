"""Incident state machine (AGENTS.md 5.4): transitions, thresholds, pause, constraints."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.incidents.services import STATE_FIELDS, evaluate
from pulsewatch.monitors.models import Monitor
from pulsewatch.monitors.services import pause_monitor, resume_monitor

pytestmark = pytest.mark.django_db

T0 = timezone.now().replace(microsecond=0) - timedelta(hours=1)


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


class Clock:
    def __init__(self):
        self.now = T0

    def tick(self):
        self.now += timedelta(minutes=1)
        return self.now


@pytest.fixture
def record(monitor):
    """Store one check result and evaluate it the way run_check does."""
    clock = Clock()

    def _record(ok, error_type="status", detail="expected status 200, got 503"):
        at = clock.tick()
        with transaction.atomic():
            locked = Monitor.objects.select_for_update().only(*STATE_FIELDS).get(pk=monitor.pk)
            result = CheckResult.objects.create(
                monitor=monitor,
                checked_at=at,
                ok=ok,
                error_type="" if ok else error_type,
                error_detail="" if ok else detail,
            )
            transition = evaluate(locked, result)
        monitor.refresh_from_db()
        return transition

    return _record


def test_first_success_goes_up_without_event(monitor, record):
    assert record(ok=True) is None

    assert monitor.state == Monitor.State.UP
    assert monitor.consecutive_successes == 1
    assert not Incident.objects.exists()


def test_failures_below_threshold_keep_state(monitor, record):
    record(ok=True)
    assert record(ok=False) is None
    assert record(ok=False) is None

    assert monitor.state == Monitor.State.UP
    assert monitor.consecutive_failures == 2
    assert not Incident.objects.exists()


def test_reaching_fail_threshold_opens_incident(monitor, record):
    record(ok=True)  # T0+1
    record(ok=False)  # T0+2: first failure of the streak
    record(ok=False)
    transition = record(ok=False, detail="expected status 200, got 502")  # T0+4

    assert transition is not None
    assert transition.event == "down"
    assert monitor.state == Monitor.State.DOWN
    incident = Incident.objects.get()
    assert transition.incident == incident
    assert incident.is_open
    assert incident.started_at == T0 + timedelta(minutes=2)
    assert incident.detected_at == T0 + timedelta(minutes=4)
    assert incident.cause == CheckResult.Error.STATUS
    assert incident.cause_detail == "expected status 200, got 502"


def test_unknown_monitor_can_go_down(monitor, record):
    for _ in range(3):
        transition = record(ok=False, error_type="timeout", detail="timed out")

    assert transition.event == "down"
    assert Incident.objects.get().cause == CheckResult.Error.TIMEOUT
    assert Incident.objects.get().started_at == T0 + timedelta(minutes=1)


def test_further_failures_update_the_open_incident_only(monitor, record):
    for _ in range(3):
        record(ok=False)
    assert record(ok=False) is None
    assert record(ok=False) is None

    incident = Incident.objects.get()
    assert incident.last_failure_at == T0 + timedelta(minutes=5)
    assert monitor.consecutive_failures == 5


def test_recovery_closes_incident_with_up_event(monitor, record):
    for _ in range(3):
        record(ok=False)
    transition = record(ok=True)

    assert transition.event == "up"
    assert monitor.state == Monitor.State.UP
    incident = Incident.objects.get()
    assert incident.resolved_at == T0 + timedelta(minutes=4)
    assert incident.duration == timedelta(minutes=3)
    assert transition.incident == incident


def test_recover_threshold_needs_consecutive_successes(monitor, record):
    Monitor.objects.filter(pk=monitor.pk).update(recover_threshold=2)
    for _ in range(3):
        record(ok=False)

    assert record(ok=True) is None
    assert record(ok=False) is None  # streak broken
    assert record(ok=True) is None
    assert monitor.state == Monitor.State.DOWN
    assert record(ok=True).event == "up"
    assert not Incident.objects.filter(resolved_at__isnull=True).exists()


def test_custom_fail_threshold(monitor, record):
    Monitor.objects.filter(pk=monitor.pk).update(fail_threshold=1)

    assert record(ok=False).event == "down"


def test_one_down_and_one_up_event_per_incident(monitor, record):
    events = [record(ok=ok) for ok in [False] * 6 + [True] * 3]
    assert [t.event for t in events if t] == ["down", "up"]


def test_second_outage_opens_a_new_incident(monitor, record):
    for ok in [False] * 3 + [True] + [False] * 3:
        record(ok=ok)

    assert Incident.objects.count() == 2
    assert Incident.objects.filter(resolved_at__isnull=True).count() == 1


def test_paused_monitor_records_but_does_not_change_state(monitor, record):
    pause_monitor(monitor)
    for _ in range(3):
        assert record(ok=False) is None

    assert monitor.state == Monitor.State.PAUSED
    assert monitor.consecutive_failures == 0
    assert CheckResult.objects.count() == 3
    assert not Incident.objects.exists()


def test_pause_closes_open_incident(monitor, record):
    for _ in range(3):
        record(ok=False)

    pause_monitor(monitor)

    monitor.refresh_from_db()
    assert monitor.state == Monitor.State.PAUSED
    assert monitor.is_active is False
    assert Incident.objects.get().resolved_at is not None


def test_resume_starts_over_from_unknown(monitor, record):
    for _ in range(3):
        record(ok=False)
    pause_monitor(monitor)
    resume_monitor(monitor)
    monitor.refresh_from_db()
    assert monitor.state == Monitor.State.UNKNOWN

    # A new failure streak after resuming starts the next incident at its own first failure.
    for _ in range(3):
        record(ok=False)
    newest = Incident.objects.filter(resolved_at__isnull=True).get()
    assert newest.started_at == T0 + timedelta(minutes=4)


def test_only_one_open_incident_per_monitor(monitor):
    now = timezone.now()
    fields = {"started_at": now, "detected_at": now, "last_failure_at": now, "cause": "dns"}
    Incident.objects.create(monitor=monitor, **fields)
    Incident.objects.create(monitor=monitor, resolved_at=now, **fields)  # closed ones are fine

    with pytest.raises(IntegrityError), transaction.atomic():
        Incident.objects.create(monitor=monitor, **fields)


def test_incidents_are_deleted_with_the_monitor(monitor, record):
    for _ in range(3):
        record(ok=False)

    monitor.delete()

    assert not Incident.objects.exists()


def test_open_incident_duration_grows(monitor):
    started = timezone.now() - timedelta(minutes=10)
    incident = Incident.objects.create(
        monitor=monitor,
        started_at=started,
        detected_at=started,
        last_failure_at=started,
        cause="dns",
    )

    assert incident.duration >= timedelta(minutes=10)
    assert "ongoing" in str(incident)
