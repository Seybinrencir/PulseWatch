"""Notification outbox (AGENTS.md 5.5): queuing, dispatch, retries, ordering, idempotency."""

import contextlib
import json
from datetime import timedelta

import httpx
import pytest
import respx
import time_machine
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from pulsewatch.checks.services import run_check
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import Monitor
from pulsewatch.monitors.services import pause_monitor
from pulsewatch.notifications import outbox, tasks
from pulsewatch.notifications.models import NotificationChannel, NotificationDelivery
from tests.conftest import BOT_TOKEN
from tests.engine.conftest import PUBLIC_IP, FakeResolver, respond

pytestmark = pytest.mark.django_db

Status = NotificationDelivery.Status


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(
        owner=user, name="Example", url="https://example.com/", fail_threshold=1
    )


@pytest.fixture
def check(monitor):
    """Run a real check against a fake site that answers with `status`."""

    def _check(status):
        dns = FakeResolver()
        dns.add("example.com", PUBLIC_IP)
        router = respx.Router()
        router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(status))
        return run_check(monitor, resolver=dns, transport=httpx.MockTransport(router.handler))

    return _check


@pytest.fixture
def work(django_capture_on_commit_callbacks):
    """One beat tick plus a worker that handles everything it enqueued."""

    def _work():
        sent = []
        with django_capture_on_commit_callbacks(execute=True):
            outbox.dispatch_due(lambda *args: sent.append(args))
        for delivery_id, attempts in sent:
            outbox.deliver(delivery_id, attempts)
        return len(sent)

    return _work


def make_delivery(channel, monitor, event="down", **kwargs):
    now = timezone.now()
    incident, _ = Incident.objects.get_or_create(
        monitor=monitor,
        defaults={
            "started_at": now,
            "detected_at": now,
            "last_failure_at": now,
            "cause": "dns",
        },
    )
    return NotificationDelivery.objects.create(
        channel=channel, incident=incident, event=event, **kwargs
    )


# --- Queuing -----------------------------------------------------------------------


def test_outage_end_to_end(monitor, check, make_channel, telegram_api, work):
    make_channel(monitors=[monitor])

    check(200)
    assert work() == 0  # the first success is not news
    check(503)
    assert work() == 1
    check(503)
    assert work() == 0
    check(200)
    assert work() == 1
    check(200)
    assert work() == 0

    texts = [json.loads(call.request.content)["text"] for call in telegram_api.calls]
    assert ["DOWN" in texts[0], "UP" in texts[1]] == [True, True]
    assert len(texts) == 2
    assert set(NotificationDelivery.objects.values_list("status", "attempts")) == {(Status.SENT, 1)}


def test_every_linked_active_channel_gets_one_row(monitor, check, make_channel):
    first = make_channel(monitors=[monitor])
    second = make_channel("webhook", monitors=[monitor])
    make_channel(monitors=[monitor], is_active=False)
    make_channel()  # not linked

    check(503)

    rows = NotificationDelivery.objects.values_list("channel_id", "event", "status")
    assert set(rows) == {(first.pk, "down", "pending"), (second.pk, "down", "pending")}


def test_rows_are_rolled_back_with_the_state_change(monitor, check, make_channel, monkeypatch):
    make_channel(monitors=[monitor])

    def broken(*args, **kwargs):
        raise DatabaseError("outbox unavailable")

    monkeypatch.setattr(NotificationDelivery.objects, "bulk_create", broken)
    with pytest.raises(DatabaseError), transaction.atomic():
        check(503)

    monitor.refresh_from_db()
    assert monitor.state == Monitor.State.UNKNOWN
    assert not Incident.objects.exists()


def test_checks_do_not_decrypt_channels(monitor, check, make_channel):
    """A wrong FERNET_KEY breaks sending, not checking."""
    channel = make_channel(monitors=[monitor])
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE notifications_notificationchannel SET config = 'garbage' WHERE id = %s",
            [channel.pk],
        )

    check(503)

    delivery = NotificationDelivery.objects.defer("channel__config").get()
    outbox.deliver(delivery.pk, 0)
    delivery.refresh_from_db()
    assert delivery.status == Status.PENDING
    assert "FERNET_KEY" in delivery.last_error


def test_pausing_sends_nothing(monitor, check, make_channel):
    make_channel(monitors=[monitor])
    check(503)

    pause_monitor(monitor)

    assert list(NotificationDelivery.objects.values_list("event", flat=True)) == ["down"]


# --- Dispatch ----------------------------------------------------------------------


def test_tasks_pass_the_attempt_count(
    monitor, make_channel, monkeypatch, django_capture_on_commit_callbacks
):
    delivery = make_delivery(make_channel(), monitor, attempts=2)
    calls = []
    monkeypatch.setattr(tasks.send_delivery, "delay", lambda *args: calls.append(args))

    with django_capture_on_commit_callbacks(execute=True):
        assert tasks.dispatch_due_deliveries() == 1

    assert calls == [(delivery.pk, 2)]


def test_a_dispatched_row_is_leased(monitor, make_channel, django_capture_on_commit_callbacks):
    make_delivery(make_channel(), monitor)
    calls = []

    def tick():
        with django_capture_on_commit_callbacks(execute=True):
            return outbox.dispatch_due(lambda *args: calls.append(args))

    with time_machine.travel(timezone.now(), tick=False) as clock:
        assert tick() == 1
        assert tick() == 0
        clock.shift(outbox.LEASE)  # the worker died without an outcome
        assert tick() == 1


def test_up_waits_for_down(monitor, make_channel, telegram_api, work):
    channel = make_channel()
    telegram_api.mock(side_effect=respond(502))
    down = make_delivery(channel, monitor)
    with time_machine.travel(timezone.now(), tick=False) as clock:
        assert work() == 1
        up = make_delivery(channel, monitor, event="up")
        assert work() == 0

        telegram_api.mock(side_effect=respond(200, '{"ok": true}'))
        clock.shift(timedelta(minutes=1))
        assert work() == 1  # only "down"
        assert work() == 1  # now "up"

    down.refresh_from_db()
    up.refresh_from_db()
    assert down.status == up.status == Status.SENT


def test_up_of_another_channel_does_not_wait(monitor, make_channel, telegram_api, work):
    slow, fast = make_channel(), make_channel()
    make_delivery(slow, monitor, next_attempt_at=timezone.now() + timedelta(minutes=5))
    make_delivery(fast, monitor, event="up")

    assert work() == 1


def test_broker_errors_do_not_stop_the_other_rows(
    monitor, make_channel, django_capture_on_commit_callbacks
):
    first = make_delivery(make_channel(), monitor)
    second = make_delivery(make_channel(), monitor)
    reached = []

    def enqueue(delivery_id, attempts):
        reached.append(delivery_id)
        if delivery_id == first.pk:
            raise ConnectionError("redis is down")

    with django_capture_on_commit_callbacks() as callbacks:
        outbox.dispatch_due(enqueue)
    for callback in callbacks:
        with contextlib.suppress(ConnectionError):
            callback()

    assert reached == [first.pk, second.pk]


# --- Delivery ----------------------------------------------------------------------


def test_retries_then_gives_up(monitor, make_channel, telegram_api, work):
    telegram_api.mock(side_effect=respond(502))
    delivery = make_delivery(make_channel(), monitor)

    with time_machine.travel(timezone.now(), tick=False) as clock:
        for minutes in (1, 5, 15, 30):
            assert work() == 1
            delivery.refresh_from_db()
            assert delivery.status == Status.PENDING
            assert delivery.next_attempt_at == timezone.now() + timedelta(minutes=minutes)
            clock.shift(timedelta(minutes=minutes) - timedelta(seconds=1))
            assert work() == 0
            clock.shift(timedelta(seconds=1))
        assert work() == 1
        clock.shift(timedelta(days=1))
        assert work() == 0

    delivery.refresh_from_db()
    assert delivery.status == Status.FAILED
    assert delivery.attempts == outbox.MAX_ATTEMPTS == 5
    assert delivery.last_error == "Telegram answered with 502: no description"


def test_permanent_errors_are_not_retried(monitor, make_channel, telegram_api, work):
    body = '{"ok": false, "description": "Forbidden: bot was blocked by the user"}'
    telegram_api.mock(side_effect=respond(403, body))
    delivery = make_delivery(make_channel(), monitor)

    work()

    delivery.refresh_from_db()
    assert delivery.status == Status.FAILED
    assert delivery.attempts == 1
    assert "bot was blocked" in delivery.last_error


@pytest.mark.parametrize(("retry_after", "expected"), [(3, 60), (400, 400)])
def test_retry_after_is_never_undercut(
    monitor, make_channel, telegram_api, work, retry_after, expected
):
    body = json.dumps({"ok": False, "parameters": {"retry_after": retry_after}})
    telegram_api.mock(side_effect=respond(429, body))
    delivery = make_delivery(make_channel(), monitor)

    with time_machine.travel(timezone.now(), tick=False):
        work()
        delivery.refresh_from_db()
        assert delivery.next_attempt_at == timezone.now() + timedelta(seconds=expected)


def test_a_redelivered_task_sends_nothing(monitor, make_channel, telegram_api):
    delivery = make_delivery(make_channel(), monitor)

    outbox.deliver(delivery.pk, 0)
    outbox.deliver(delivery.pk, 0)
    outbox.deliver(999_999, 0)

    assert telegram_api.call_count == 1


def test_a_lost_last_attempt_is_marked_failed(monitor, make_channel, work):
    delivery = make_delivery(make_channel(), monitor, attempts=outbox.MAX_ATTEMPTS)

    assert work() == 0

    delivery.refresh_from_db()
    assert delivery.status == Status.FAILED
    assert "interrupted" in delivery.last_error


def test_a_channel_turned_off_meanwhile_gets_nothing(monitor, make_channel, telegram_api, work):
    channel = make_channel()
    delivery = make_delivery(channel, monitor)
    NotificationChannel.objects.filter(pk=channel.pk).update(is_active=False)

    work()

    delivery.refresh_from_db()
    assert delivery.status == Status.FAILED
    assert delivery.last_error == "the channel is turned off"
    assert not telegram_api.called


def test_unexpected_errors_are_recorded_without_secrets(
    monitor, make_channel, telegram_api, work, caplog
):
    telegram_api.mock(side_effect=RuntimeError(f"bug near /bot{BOT_TOKEN}/"))
    delivery = make_delivery(make_channel(), monitor)

    work()

    delivery.refresh_from_db()
    assert delivery.status == Status.PENDING
    assert delivery.last_error == "unexpected error (RuntimeError); see the worker log"
    assert BOT_TOKEN not in caplog.text
    assert "telegram.py" in caplog.text  # still says where it happened


def test_config_is_encrypted_at_rest(make_channel):
    channel = make_channel()

    with connection.cursor() as cursor:
        cursor.execute("SELECT config FROM notifications_notificationchannel")
        ((stored,),) = cursor.fetchall()

    assert BOT_TOKEN not in stored
    assert "chat_id" not in stored
    channel.refresh_from_db()
    assert channel.config["bot_token"] == BOT_TOKEN
