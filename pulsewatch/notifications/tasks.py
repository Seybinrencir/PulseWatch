"""Celery tasks: the periodic outbox dispatcher and one task per message."""

from celery import shared_task

from . import outbox


@shared_task(acks_late=True)
def dispatch_due_deliveries() -> int:
    """Run by beat every DISPATCH_INTERVAL_S seconds."""
    return outbox.dispatch_due(_enqueue_delivery)


def _enqueue_delivery(delivery_id: int, attempts: int) -> None:
    send_delivery.delay(delivery_id, attempts)


# A send is bounded by its own 10 s timeouts; these limits are a safety net and stay well
# below outbox.LEASE.
@shared_task(acks_late=True, soft_time_limit=60, time_limit=75)
def send_delivery(delivery_id: int, attempts: int) -> None:
    """Send one message. Idempotent: a redelivered task finds the attempt already counted."""
    outbox.deliver(delivery_id, attempts)
