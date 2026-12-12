"""Dispatcher, Celery tasks and their configuration (AGENTS.md 5.2). No broker, no network."""

import threading
from datetime import timedelta

import pytest
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from config.celery import app
from pulsewatch.checks import tasks
from pulsewatch.checks.dispatcher import dispatch_due
from pulsewatch.checks.models import CheckResult
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db


def make_monitor(owner, *, due_in=-1, **kwargs):
    defaults = {"name": "Example", "url": "https://example.com/", "interval_s": 60}
    defaults.update(kwargs)
    monitor = Monitor.objects.create(owner=owner, **defaults)
    Monitor.objects.filter(pk=monitor.pk).update(
        next_check_at=timezone.now() + timedelta(seconds=due_in)
    )
    return monitor


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, monitor_id, dispatched_at):
        self.calls.append((monitor_id, dispatched_at))

    @property
    def ids(self):
        return [monitor_id for monitor_id, _ in self.calls]


def test_due_monitors_are_enqueued_after_commit(user, django_capture_on_commit_callbacks):
    monitor = make_monitor(user)
    enqueue = Recorder()

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert dispatch_due(enqueue) == 1
        assert enqueue.calls == []  # nothing is sent before the transaction commits

    assert len(callbacks) == 1
    assert enqueue.ids == [monitor.pk]


def test_next_check_is_moved_one_interval_ahead(user, django_capture_on_commit_callbacks):
    monitor = make_monitor(user, interval_s=120)
    enqueue = Recorder()

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due(enqueue)

    monitor.refresh_from_db()
    (_, dispatched_at) = enqueue.calls[0]
    assert monitor.next_check_at == dispatched_at + timedelta(seconds=120)


def test_inactive_and_future_monitors_are_skipped(user, django_capture_on_commit_callbacks):
    due = make_monitor(user, name="due")
    make_monitor(user, name="later", due_in=30)
    paused = make_monitor(user, name="paused")
    Monitor.objects.filter(pk=paused.pk).update(is_active=False, state=Monitor.State.PAUSED)
    enqueue = Recorder()

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due(enqueue)

    assert enqueue.ids == [due.pk]


def test_a_dispatched_monitor_is_not_dispatched_again(user, django_capture_on_commit_callbacks):
    make_monitor(user)
    enqueue = Recorder()

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due(enqueue)
        dispatch_due(enqueue)

    assert len(enqueue.calls) == 1


def test_most_overdue_first_and_batch_limit(user, django_capture_on_commit_callbacks, caplog):
    newest = make_monitor(user, name="a", due_in=-1)
    oldest = make_monitor(user, name="b", due_in=-300)
    middle = make_monitor(user, name="c", due_in=-60)
    enqueue = Recorder()

    with django_capture_on_commit_callbacks(execute=True):
        assert dispatch_due(enqueue, limit=2) == 2
    assert enqueue.ids == [oldest.pk, middle.pk]
    assert "batch limit" in caplog.text

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due(enqueue, limit=2)
    assert enqueue.ids[-1] == newest.pk


def test_dispatch_task_sends_run_check(user, monkeypatch, django_capture_on_commit_callbacks):
    monitor = make_monitor(user)
    sent = []
    monkeypatch.setattr(tasks.run_check, "delay", lambda *args: sent.append(args))

    with django_capture_on_commit_callbacks(execute=True):
        assert tasks.dispatch_due_checks() == 1

    ((monitor_id, stamp),) = sent
    assert monitor_id == monitor.pk
    assert isinstance(stamp, float)


def test_broker_error_does_not_stop_other_monitors(user, django_capture_on_commit_callbacks):
    first = make_monitor(user, name="a", due_in=-20)
    second = make_monitor(user, name="b", due_in=-10)
    sent = []

    def flaky(monitor_id, dispatched_at):
        if monitor_id == first.pk:
            raise ConnectionError("broker down")
        sent.append(monitor_id)

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due(flaky)

    assert sent == [second.pk]


# ---- run_check task ----------------------------------------------------------------


@pytest.fixture
def fake_service(monkeypatch):
    calls = []

    def fake(monitor, *, dispatched_at=None):
        calls.append((monitor.pk, dispatched_at))

    monkeypatch.setattr(tasks.services, "run_check", fake)
    return calls


def test_run_check_task_checks_the_monitor(user, fake_service):
    monitor = make_monitor(user)
    stamp = timezone.now().timestamp()

    tasks.run_check(monitor.pk, stamp)

    ((monitor_id, dispatched_at),) = fake_service
    assert monitor_id == monitor.pk
    assert dispatched_at.timestamp() == pytest.approx(stamp)
    assert dispatched_at.tzinfo is not None


def test_run_check_task_skips_deleted_and_paused_monitors(user, fake_service):
    paused = make_monitor(user)
    Monitor.objects.filter(pk=paused.pk).update(is_active=False)

    tasks.run_check(paused.pk, timezone.now().timestamp())
    tasks.run_check(999_999, timezone.now().timestamp())

    assert fake_service == []


def test_redelivered_task_is_a_no_op(user, fake_service):
    monitor = make_monitor(user)
    dispatched = timezone.now()
    Monitor.objects.filter(pk=monitor.pk).update(last_checked_at=dispatched + timedelta(seconds=1))

    tasks.run_check(monitor.pk, dispatched.timestamp())

    assert fake_service == []


def test_run_check_task_skips_unsupported_types(user, caplog):
    monitor = make_monitor(user, type=Monitor.Type.TCP, url="", host="example.com", port=22)

    tasks.run_check(monitor.pk, None)

    assert "cannot be checked yet" in caplog.text
    assert not CheckResult.objects.exists()


# ---- configuration -----------------------------------------------------------------


def test_beat_runs_the_dispatchers_every_five_seconds_and_nothing_per_monitor():
    schedule = {
        entry["task"]: entry["schedule"] for entry in settings.CELERY_BEAT_SCHEDULE.values()
    }
    assert schedule.pop("pulsewatch.checks.tasks.nightly_retention")
    assert schedule == {
        "pulsewatch.checks.tasks.dispatch_due_checks": 5.0,
        "pulsewatch.notifications.tasks.dispatch_due_deliveries": 5.0,
    }


def test_tasks_are_registered_with_acks_late():
    app.loader.import_default_modules()
    for name in (
        "checks.tasks.dispatch_due_checks",
        "checks.tasks.run_check",
        "notifications.tasks.dispatch_due_deliveries",
        "notifications.tasks.send_delivery",
    ):
        assert app.tasks[f"pulsewatch.{name}"].acks_late is True
    assert app.conf.worker_prefetch_multiplier == 1
    assert app.conf.worker_pool == "prefork"
    assert app.conf.worker_concurrency == 8


# ---- SKIP LOCKED (needs PostgreSQL; CI runs it) --------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    not connection.features.has_select_for_update_skip_locked,
    reason="needs a database with FOR UPDATE SKIP LOCKED (PostgreSQL)",
)
def test_locked_monitors_are_skipped_by_a_concurrent_dispatcher(user):
    locked = make_monitor(user, name="locked", due_in=-20)
    free = make_monitor(user, name="free", due_in=-10)
    holding = threading.Event()
    release = threading.Event()

    def hold_lock():
        try:
            with transaction.atomic():
                list(Monitor.objects.select_for_update().filter(pk=locked.pk))
                holding.set()
                release.wait(timeout=10)
        finally:
            connection.close()

    other = threading.Thread(target=hold_lock)
    other.start()
    try:
        assert holding.wait(timeout=10)
        enqueue = Recorder()
        dispatch_due(enqueue)  # commits for real: callbacks run
        assert enqueue.ids == [free.pk]
    finally:
        release.set()
        other.join()
