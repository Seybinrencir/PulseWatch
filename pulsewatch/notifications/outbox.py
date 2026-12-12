"""The notification outbox (AGENTS.md 5.5).

1. `queue_transition` writes one `NotificationDelivery` per linked channel, in the same
   transaction as the monitor's state change. Nothing is sent and no broker is needed, so
   a notification problem can never hold up a check.
2. `dispatch_due`, run by beat every few seconds, picks the rows whose `next_attempt_at`
   has passed and enqueues one `send_delivery` task for each.
3. `deliver`, run by a worker, sends one message and records the outcome. Failures are
   retried after `RETRY_DELAYS`, then the row is marked `failed`.

Delivery is at least once: a worker that dies between sending a message and recording it
leaves a row that is sent again.
"""

import logging
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone, translation

from pulsewatch.core.encryption import DecryptionError

from .channels import SENDERS, SendError
from .messages import delivery_message, preview_message
from .models import MAX_ERROR_LENGTH, MonitorChannel, NotificationChannel, NotificationDelivery

if TYPE_CHECKING:
    from pulsewatch.incidents.services import Transition

logger = logging.getLogger(__name__)

# Wait after the 1st, 2nd, ... failed attempt.
RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=30),
)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
BATCH_SIZE = 100
# A dispatched row that has no outcome after this long is dispatched again (its worker
# died). Must be longer than the task's time limit.
LEASE = timedelta(minutes=3)

# enqueue(delivery_id, attempts_so_far)
Enqueue = Callable[[int, int], object]

_Status = NotificationDelivery.Status
_Event = NotificationDelivery.Event


def queue_transition(transition: "Transition") -> None:
    """Write the outbox rows for a state change. Call it inside that transaction."""
    incident = transition.incident
    channel_ids = MonitorChannel.objects.filter(
        monitor_id=incident.monitor_id, channel__is_active=True
    ).values_list("channel_id", flat=True)
    NotificationDelivery.objects.bulk_create(
        [
            NotificationDelivery(
                channel_id=channel_id, incident=incident, event=_Event(transition.event)
            )
            for channel_id in channel_ids
        ],
        # One row per incident, channel and event, whatever happens.
        ignore_conflicts=True,
    )


def dispatch_due(enqueue: Enqueue, *, limit: int = BATCH_SIZE) -> int:
    """Enqueue every delivery that is due; return how many were enqueued."""
    with transaction.atomic():
        now = timezone.now()
        # "up" waits until the same incident's "down" is sent or given up, so a channel
        # that was unreachable for a while does not get them in the wrong order.
        unfinished_down = NotificationDelivery.objects.filter(
            channel_id=OuterRef("channel_id"),
            incident_id=OuterRef("incident_id"),
            event=_Event.DOWN,
            status=_Status.PENDING,
        )
        due = list(
            NotificationDelivery.objects.select_for_update(skip_locked=True)
            .filter(status=_Status.PENDING, next_attempt_at__lte=now)
            .filter(Q(event=_Event.DOWN) | ~Exists(unfinished_down))
            .order_by("next_attempt_at", "id")[:limit]
        )
        dispatched = 0
        for delivery in due:
            if delivery.attempts >= MAX_ATTEMPTS:
                # The last attempt's worker died before it could record the outcome.
                delivery.status = _Status.FAILED
                delivery.last_error = delivery.last_error or "the sending worker was interrupted"
                continue
            delivery.next_attempt_at = now + LEASE
            # robust: a broker error for one row must not stop the others; the row is
            # dispatched again when its lease ends.
            transaction.on_commit(_sender(enqueue, delivery.pk, delivery.attempts), robust=True)
            dispatched += 1
        NotificationDelivery.objects.bulk_update(due, ["status", "last_error", "next_attempt_at"])
    return dispatched


def _sender(enqueue: Enqueue, delivery_id: int, attempts: int) -> Callable[[], None]:
    def send_delivery() -> None:
        enqueue(delivery_id, attempts)

    return send_delivery


def deliver(delivery_id: int, attempts: int) -> None:
    """Send one delivery. `attempts` is the count it was dispatched with.

    Counting the attempt first claims it: a redelivered or duplicate task finds a
    different count and does nothing.
    """
    claimed = NotificationDelivery.objects.filter(
        pk=delivery_id, status=_Status.PENDING, attempts=attempts
    ).update(attempts=attempts + 1)
    if not claimed:
        logger.info("Delivery %s was already handled; skipped", delivery_id)
        return

    delivery = (
        NotificationDelivery.objects.select_related("channel", "incident__monitor")
        # Encrypted columns: a wrong FERNET_KEY must fail inside _as_send_error below.
        .defer("channel__config", "incident__monitor__headers")
        .filter(pk=delivery_id)
        .first()
    )
    if delivery is None:
        return  # its channel or monitor was deleted meanwhile

    channel = delivery.channel
    try:
        if not channel.is_active:
            raise SendError("the channel is turned off", permanent=True)
        with _as_send_error(), translation.override(channel.language):
            SENDERS[channel.kind](channel, delivery_message(delivery))
    except SendError as exc:
        _record_failure(delivery, exc)
        return
    NotificationDelivery.objects.filter(pk=delivery.pk).update(
        status=_Status.SENT, sent_at=timezone.now(), last_error=""
    )
    logger.info("Delivery %s (%s) sent to channel %s", delivery.pk, delivery.event, channel.pk)


def send_test(channel: NotificationChannel) -> None:
    """Send a test message right now. Raises SendError when it was not accepted."""
    with _as_send_error(), translation.override(channel.language):
        SENDERS[channel.kind](channel, preview_message(channel))


def _record_failure(delivery: NotificationDelivery, error: SendError) -> None:
    now = timezone.now()
    last_error = error.detail[:MAX_ERROR_LENGTH]
    rows = NotificationDelivery.objects.filter(pk=delivery.pk)
    if error.permanent or delivery.attempts >= MAX_ATTEMPTS:
        rows.update(status=_Status.FAILED, last_error=last_error)
        outcome = "given up"
    else:
        # Never sooner than the receiver asked for, never sooner than our own delay: a
        # short retry_after during a burst must not use up all attempts within seconds.
        delay = max(RETRY_DELAYS[delivery.attempts - 1], timedelta(seconds=error.retry_after or 0))
        rows.update(next_attempt_at=now + delay, last_error=last_error)
        outcome = f"next attempt in {int(delay.total_seconds())} s"
    logger.warning(
        "Delivery %s to channel %s failed (attempt %d of %d, %s): %s",
        delivery.pk,
        delivery.channel_id,
        delivery.attempts,
        MAX_ATTEMPTS,
        outcome,
        last_error,
    )


@contextmanager
def _as_send_error() -> Iterator[None]:
    """Turn anything unexpected into a SendError that is safe to store."""
    try:
        yield
    except SendError:
        raise
    except DecryptionError as exc:
        raise SendError(str(exc)) from None
    except Exception as exc:
        # The exception's own message could quote a URL with a token in it, so only its
        # type and the code locations are logged.
        logger.error(
            "Unexpected %s while sending a notification:\n%s",
            type(exc).__name__,
            "".join(traceback.format_tb(exc.__traceback__)),
        )
        raise SendError(f"unexpected error ({type(exc).__name__}); see the worker log") from None
