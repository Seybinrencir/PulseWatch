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
from pulsewatch.engine.dns import Lookup, run_dns_check
from pulsewatch.engine.http import run_http_check
from pulsewatch.engine.netguard import Resolver
from pulsewatch.engine.ssl import run_ssl_check
from pulsewatch.engine.tcp import run_tcp_check
from pulsewatch.engine.types import (
    CheckOutcome,
    DnsCheckSpec,
    HttpCheckSpec,
    SslCheckSpec,
    TcpCheckSpec,
)
from pulsewatch.incidents.services import STATE_FIELDS, evaluate
from pulsewatch.monitors.models import DEFAULT_SSL_PORT, Monitor
from pulsewatch.notifications.outbox import queue_transition

from .models import CheckResult

logger = logging.getLogger(__name__)


def http_spec(monitor: Monitor) -> HttpCheckSpec:
    return HttpCheckSpec(
        url=monitor.url,
        user_agent=settings.PULSEWATCH_USER_AGENT,
        method=monitor.method,
        headers=dict(monitor.headers or {}),
        body=monitor.body,
        expected_status=monitor.expected_status,
        keyword=monitor.keyword if monitor.type == Monitor.Type.KEYWORD else "",
        timeout_s=float(monitor.timeout_s),
    )


def _run_engine(
    monitor: Monitor,
    resolver: Resolver | None,
    transport: httpx.BaseTransport | None,
    dns_lookup: Lookup | None,
) -> CheckOutcome:
    """Run the kind of check that fits the monitor's type."""
    policy, timeout_s = net_policy(), float(monitor.timeout_s)
    if monitor.type == Monitor.Type.DNS:
        dns_spec = DnsCheckSpec(
            name=monitor.host,
            record_type=monitor.record_type,
            server=monitor.dns_server,
            expected=monitor.expected_answer,
            timeout_s=timeout_s,
        )
        return run_dns_check(dns_spec, policy, lookup=dns_lookup)
    if monitor.type == Monitor.Type.TCP:
        # Monitor.clean() requires a port; 0 would fail the check, not crash it.
        tcp_spec = TcpCheckSpec(host=monitor.host, port=monitor.port or 0, timeout_s=timeout_s)
        return run_tcp_check(tcp_spec, policy, resolver=resolver)
    if monitor.type == Monitor.Type.SSL:
        ssl_spec = SslCheckSpec(
            host=monitor.host,
            port=monitor.port or DEFAULT_SSL_PORT,
            cert_expiry_days=monitor.cert_expiry_days,
            timeout_s=timeout_s,
        )
        return run_ssl_check(ssl_spec, policy, resolver=resolver)
    return run_http_check(http_spec(monitor), policy, resolver=resolver, transport=transport)


def run_check(
    monitor: Monitor,
    *,
    dispatched_at: datetime | None = None,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
    dns_lookup: Lookup | None = None,
) -> CheckResult | None:
    """Check `monitor` once, store the result, update its state and return the result.

    The network call runs outside any transaction so a slow target never holds a
    database lock; storing the result, evaluating it and queuing its notifications happen
    in one transaction with the monitor row locked. Returns None when nothing was
    stored: the monitor was deleted meanwhile, or (for a scheduled check, `dispatched_at`
    set) it was already checked after it was dispatched, which makes a redelivered task
    harmless.
    `resolver`, `transport` and `dns_lookup` replace DNS and the network in tests.
    """
    checked_at = timezone.now()
    outcome = _run_engine(monitor, resolver, transport, dns_lookup)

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
        Monitor.objects.filter(pk=current.pk).update(
            last_checked_at=checked_at, cert_expires_at=outcome.cert_expires_at
        )
        transition = evaluate(current, result)
        if transition is not None:
            # Same transaction as the state change: both are stored or neither is.
            queue_transition(transition)

    monitor.last_checked_at = checked_at
    monitor.cert_expires_at = outcome.cert_expires_at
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
