"""Run checks and store their results.

`run_check` is synchronous for now: the "Check now" button calls it directly. In phase 3
the Celery task `run_check` wraps it and the incident state machine evaluates the result.
"""

import logging

import httpx
from django.conf import settings
from django.utils import timezone

from pulsewatch.engine.http import run_http_check
from pulsewatch.engine.netguard import NetPolicy, Resolver
from pulsewatch.engine.types import CheckSpec
from pulsewatch.monitors.models import Monitor

from .models import CheckResult

logger = logging.getLogger(__name__)

HTTP_TYPES = frozenset({Monitor.Type.HTTP, Monitor.Type.KEYWORD})


class UnsupportedMonitorType(ValueError):
    """The monitor's type has no check implementation yet (TCP and SSL arrive in v0.2)."""


def net_policy() -> NetPolicy:
    return NetPolicy(
        allow_private=settings.PULSEWATCH_ALLOW_PRIVATE_TARGETS,
        allowlist=settings.PULSEWATCH_TARGET_ALLOWLIST,
    )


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
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
) -> CheckResult:
    """Check `monitor` once, store the result and return it.

    The network call runs outside any transaction so a slow target never holds a
    database lock. `resolver` and `transport` replace DNS and the network in tests.
    """
    if monitor.type not in HTTP_TYPES:
        raise UnsupportedMonitorType(f"monitor type {monitor.type!r} cannot be checked yet")

    checked_at = timezone.now()
    outcome = run_http_check(
        build_spec(monitor), net_policy(), resolver=resolver, transport=transport
    )

    result = CheckResult.objects.create(
        monitor=monitor,
        checked_at=checked_at,
        ok=outcome.ok,
        status_code=outcome.status_code,
        response_ms=outcome.response_ms,
        error_type=outcome.error_type.value if outcome.error_type else "",
        error_detail=outcome.error_detail,
    )
    # update() instead of save(): never overwrite an edit made while the check ran.
    Monitor.objects.filter(pk=monitor.pk).update(last_checked_at=checked_at)
    monitor.last_checked_at = checked_at

    # No URL in the log line: query strings can carry secrets.
    logger.info(
        "Checked monitor %s: ok=%s error_type=%s response_ms=%s",
        monitor.pk,
        outcome.ok,
        result.error_type or "-",
        outcome.response_ms,
    )
    return result
