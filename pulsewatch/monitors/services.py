"""State changes of a monitor that are more than a field edit."""

from django.db import transaction
from django.utils import timezone

from pulsewatch.incidents.services import close_open_incident

from .models import Monitor


@transaction.atomic
def pause_monitor(monitor: Monitor) -> None:
    """Stop checking and close any open incident, without an "up" event (AGENTS.md 5.4)."""
    list(Monitor.objects.select_for_update().filter(pk=monitor.pk).values_list("pk"))
    Monitor.objects.filter(pk=monitor.pk).update(is_active=False, state=Monitor.State.PAUSED)
    close_open_incident(monitor, timezone.now())
    monitor.is_active = False
    monitor.state = Monitor.State.PAUSED


@transaction.atomic
def resume_monitor(monitor: Monitor) -> None:
    """Start checking again from a clean slate; the first check runs right away."""
    now = timezone.now()
    Monitor.objects.select_for_update().filter(pk=monitor.pk).update(
        is_active=True,
        state=Monitor.State.UNKNOWN,
        consecutive_failures=0,
        consecutive_successes=0,
        next_check_at=now,
    )
    monitor.is_active = True
    monitor.state = Monitor.State.UNKNOWN
    monitor.consecutive_failures = 0
    monitor.consecutive_successes = 0
    monitor.next_check_at = now
