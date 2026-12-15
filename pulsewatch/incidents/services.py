"""Incident state machine (AGENTS.md 5.4).

    UNKNOWN --first success--> UP                 (no notification)
    UNKNOWN/UP --fail_threshold failures--> DOWN  (incident opened, "down" event)
    DOWN --recover_threshold successes--> UP      (incident closed, "up" event)
    any --pause--> PAUSED                         (open incident closed, no event)

During a maintenance window nothing changes: results are only recorded (AGENTS.md 5.13).

The caller passes each returned `Transition` to `notifications.outbox.queue_transition`
inside the same transaction as the state change (AGENTS.md 5.5).
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pulsewatch.checks.models import CheckResult
from pulsewatch.monitors.maintenance import in_maintenance
from pulsewatch.monitors.models import Monitor

from .models import Incident

logger = logging.getLogger(__name__)

# Fields `evaluate` reads; callers lock the monitor row with `.only(*STATE_FIELDS)`.
STATE_FIELDS = (
    "id",
    "is_active",
    "state",
    "consecutive_failures",
    "consecutive_successes",
    "fail_threshold",
    "recover_threshold",
    "last_checked_at",
)


@dataclass(frozen=True, slots=True)
class Transition:
    event: Literal["down", "up"]
    incident: Incident


def evaluate(monitor: Monitor, result: CheckResult) -> Transition | None:
    """Apply one stored check result to the monitor's state and incidents.

    The caller must hold the monitor's row lock (`select_for_update` inside
    `transaction.atomic`) and pass that locked instance; its state fields are saved here.
    A paused monitor keeps its state: results of "Check now" are only recorded. So does a
    monitor in maintenance, whose counters stay as they were before the window.
    """
    if not monitor.is_active or monitor.state == Monitor.State.PAUSED:
        return None
    if in_maintenance(monitor.pk, result.checked_at):
        return None

    transition: Transition | None = None
    if result.ok:
        monitor.consecutive_successes += 1
        monitor.consecutive_failures = 0
        if monitor.state == Monitor.State.UNKNOWN:
            monitor.state = Monitor.State.UP
        elif (
            monitor.state == Monitor.State.DOWN
            and monitor.consecutive_successes >= monitor.recover_threshold
        ):
            monitor.state = Monitor.State.UP
            incident = close_open_incident(monitor, result.checked_at)
            if incident is not None:
                transition = Transition("up", incident)
    else:
        monitor.consecutive_failures += 1
        monitor.consecutive_successes = 0
        if monitor.state == Monitor.State.DOWN:
            Incident.objects.filter(monitor=monitor, resolved_at__isnull=True).update(
                last_failure_at=result.checked_at
            )
        elif monitor.consecutive_failures >= monitor.fail_threshold:
            monitor.state = Monitor.State.DOWN
            transition = Transition("down", _open_incident(monitor, result))

    Monitor.objects.filter(pk=monitor.pk).update(
        state=monitor.state,
        consecutive_failures=monitor.consecutive_failures,
        consecutive_successes=monitor.consecutive_successes,
    )
    if transition is not None:
        logger.info(
            "Monitor %s is %s (incident %s)",
            monitor.pk,
            transition.event.upper(),
            transition.incident.pk,
        )
    return transition


def close_open_incident(monitor: Monitor, at: datetime) -> Incident | None:
    """Resolve the monitor's open incident, if any, and return it."""
    incident = Incident.objects.filter(monitor=monitor, resolved_at__isnull=True).first()
    if incident is None:
        return None
    incident.resolved_at = at
    incident.save(update_fields=["resolved_at"])
    return incident


def _open_incident(monitor: Monitor, result: CheckResult) -> Incident:
    existing = Incident.objects.filter(monitor=monitor, resolved_at__isnull=True).first()
    if existing is not None:
        # Should not happen (DOWN always has an incident), but never break the unique index.
        existing.last_failure_at = result.checked_at
        existing.save(update_fields=["last_failure_at"])
        return existing
    return Incident.objects.create(
        monitor=monitor,
        started_at=_streak_start(monitor, result),
        detected_at=result.checked_at,
        last_failure_at=result.checked_at,
        cause=result.error_type,
        cause_detail=result.error_detail,
    )


def _streak_start(monitor: Monitor, result: CheckResult) -> datetime:
    """Time of the first failed check in the current run of failures."""
    recent = (
        CheckResult.objects.filter(monitor=monitor, checked_at__lte=result.checked_at)
        .order_by("-checked_at", "-id")
        .values_list("ok", "checked_at")[: monitor.consecutive_failures]
    )
    start = result.checked_at
    for ok, checked_at in recent:
        if ok:
            break
        start = checked_at
    return start
