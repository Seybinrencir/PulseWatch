"""Run checks, store their results and feed them to the incident state machine.

`run_check` is called by the Celery task of the same name (scheduled checks) and directly
by the "Check now" button, so a manual check counts towards the thresholds too.
"""

import logging
from datetime import datetime

import httpx
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from pulsewatch.core.net import net_policy
from pulsewatch.engine.http import run_http_check
from pulsewatch.engine.netguard import Resolver
from pulsewatch.engine.types import CheckSpec
from pulsewatch.incidents.services import STATE_FIELDS, evaluate
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.outbox import queue_transition

from .models import CheckResult

logger = logging.getLogger(__name__)

HTTP_TYPES = frozenset({Monitor.Type.HTTP, Monitor.Type.KEYWORD})


class UnsupportedMonitorType(ValueError):
    """The monitor's type has no check implementation yet (TCP and SSL arrive in v0.2)."""


def build_spec(monitor: Monitor) -> CheckSpec:
    return CheckSpec(
        url=monitor.url,
        user_agent=settings.PULSEWATCH_USER_AGENT,
        method=monitor.method,
        headers=dict(monitor.headers or {}),
        body=monitor.body,
        expected_status=monitor.expected_status,
        keyword=monitor.keyword if monitor.type == Monitor.Type.KEYWORD else "",
        timeout_s=float(monitor.timeout_s),
    )


def run_check(
    monitor: Monitor,
    *,
    dispatched_at: datetime | None = None,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
) -> CheckResult | None:
    """Check `monitor` once, store the result, update its state and return the result.

    The network call runs outside any transaction so a slow target never holds a
    database lock; storing the result, evaluating it and queuing its notifications happen
    in one transaction with the monitor row locked. Returns None when nothing was
    stored: the monitor was deleted meanwhile, or (for a scheduled check, `dispatched_at`
    set) it was already checked after it was dispatched, which makes a redelivered task
    harmless.
    `resolver` and `transport` replace DNS and the network in tests.
    """
    if monitor.type not in HTTP_TYPES:
        raise UnsupportedMonitorType(f"monitor type {monitor.type!r} cannot be checked yet")

    checked_at = timezone.now()
    outcome = run_http_check(
        build_spec(monitor), net_policy(), resolver=resolver, transport=transport
    )

    with transaction.atomic():
        locked = Monitor.objects.select_for_update().only(*STATE_FIELDS).filter(pk=monitor.pk)
        current = locked.first()
        if current is None:
            logger.info("Monitor %s was deleted during its check; result dropped", monitor.pk)
            return None
        if _already_checked(current, dispatched_at):
            logger.info("Monitor %s was already checked since dispatch; skipped", monitor.pk)
            return None

        result = CheckResult.objects.create(
            monitor_id=current.pk,
            checked_at=checked_at,
            ok=outcome.ok,
            status_code=outcome.status_code,
            response_ms=outcome.response_ms,
            error_type=outcome.error_type.value if outcome.error_type else "",
            error_detail=outcome.error_detail,
        )
        # update() instead of save(): never overwrite an edit made while the check ran.
        Monitor.objects.filter(pk=current.pk).update(last_checked_at=checked_at)
        transition = evaluate(current, result)
        if transition is not None:
            # Same transaction as the state change: both are stored or neither is.
            queue_transition(transition)

    monitor.last_checked_at = checked_at
    monitor.state = current.state
    monitor.consecutive_failures = current.consecutive_failures
    monitor.consecutive_successes = current.consecutive_successes

    # No URL in the log line: query strings can carry secrets.
    logger.info(
        "Checked monitor %s: ok=%s error_type=%s response_ms=%s",
        monitor.pk,
        outcome.ok,
        result.error_type or "-",
        outcome.response_ms,
    )
    return result


def _already_checked(monitor: Monitor, dispatched_at: datetime | None) -> bool:
    return (
        dispatched_at is not None
        and monitor.last_checked_at is not None
        and monitor.last_checked_at >= dispatched_at
    )
