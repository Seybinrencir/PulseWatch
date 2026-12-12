from datetime import timedelta

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from pulsewatch.checks.models import CheckResult
from pulsewatch.engine.types import MAX_DETAIL_LENGTH


class Incident(models.Model):
    """One outage of one monitor, from its first failed check until it is up again.

    A monitor has at most one open incident (`resolved_at IS NULL`), enforced by a partial
    unique index. Ownership comes from `monitor.owner`.
    """

    monitor = models.ForeignKey(
        "monitors.Monitor",
        on_delete=models.CASCADE,
        related_name="incidents",
        verbose_name=_("monitor"),
    )
    # First failed check of the streak that took the monitor down.
    started_at = models.DateTimeField(_("started at"))
    # The check that reached the failure threshold.
    detected_at = models.DateTimeField(_("detected at"))
    last_failure_at = models.DateTimeField(_("last failure at"))
    resolved_at = models.DateTimeField(_("resolved at"), null=True, blank=True)
    cause = models.CharField(_("cause"), max_length=16, choices=CheckResult.Error.choices)
    cause_detail = models.CharField(_("cause detail"), max_length=MAX_DETAIL_LENGTH, blank=True)

    class Meta:
        verbose_name = _("incident")
        verbose_name_plural = _("incidents")
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["monitor", "-started_at"], name="incident_monitor_time_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["monitor"],
                condition=models.Q(resolved_at__isnull=True),
                name="incident_one_open_per_monitor",
            ),
        ]

    def __str__(self) -> str:
        end = f"{self.resolved_at:%Y-%m-%d %H:%M:%S}" if self.resolved_at else "ongoing"
        return f"{self.monitor_id}: {self.started_at:%Y-%m-%d %H:%M:%S} - {end} ({self.cause})"

    @property
    def is_open(self) -> bool:
        return self.resolved_at is None

    @property
    def duration(self) -> timedelta:
        """Outage length so far; final once resolved."""
        return (self.resolved_at or timezone.now()) - self.started_at
