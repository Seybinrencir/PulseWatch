from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from pulsewatch.engine.types import MAX_DETAIL_LENGTH, ErrorType


class CheckResult(models.Model):
    """One check of one monitor. Raw rows are kept 30 days, then rolled up (AGENTS.md 5.7).

    Ownership comes from `monitor.owner`; the table is too hot for its own owner column.
    """

    class Error(models.TextChoices):
        # Stored values are the engine's ErrorType codes; labels are for the UI.
        TIMEOUT = ErrorType.TIMEOUT.value, _("Timeout")
        DNS = ErrorType.DNS.value, _("DNS error")
        TLS = ErrorType.TLS.value, _("TLS/SSL error")
        REFUSED = ErrorType.REFUSED.value, _("Connection failed")
        STATUS = ErrorType.STATUS.value, _("Unexpected status code")
        KEYWORD = ErrorType.KEYWORD.value, _("Keyword not found")
        BLOCKED = ErrorType.BLOCKED.value, _("Blocked target")
        CERT_EXPIRING = ErrorType.CERT_EXPIRING.value, _("Certificate expires soon")
        DNS_MISMATCH = ErrorType.DNS_MISMATCH.value, _("Unexpected DNS answer")

    id = models.BigAutoField(primary_key=True)
    monitor = models.ForeignKey(
        "monitors.Monitor",
        on_delete=models.CASCADE,
        related_name="results",
        verbose_name=_("monitor"),
    )
    checked_at = models.DateTimeField(_("checked at"), default=timezone.now)
    ok = models.BooleanField(_("OK"))
    status_code = models.PositiveSmallIntegerField(_("status code"), null=True, blank=True)
    response_ms = models.PositiveIntegerField(_("response time (ms)"), null=True, blank=True)
    error_type = models.CharField(_("error"), max_length=16, choices=Error.choices, blank=True)
    error_detail = models.CharField(_("error detail"), max_length=MAX_DETAIL_LENGTH, blank=True)

    class Meta:
        verbose_name = _("check result")
        verbose_name_plural = _("check results")
        ordering = ["-checked_at"]
        indexes = [
            models.Index(fields=["monitor", "-checked_at"], name="checkresult_monitor_time_idx"),
        ]

    def __str__(self) -> str:
        outcome = "ok" if self.ok else (self.error_type or "failed")
        return f"{self.monitor_id} @ {self.checked_at:%Y-%m-%d %H:%M:%S}: {outcome}"


class DailyStat(models.Model):
    """One monitor's checks on one day (in TIME_ZONE), kept after the raw rows are gone."""

    monitor = models.ForeignKey(
        "monitors.Monitor",
        on_delete=models.CASCADE,
        related_name="daily_stats",
        verbose_name=_("monitor"),
    )
    day = models.DateField(_("day"))
    total = models.PositiveIntegerField(_("checks"))
    ok_count = models.PositiveIntegerField(_("successful checks"))
    # Successful checks only; empty when there were none.
    avg_ms = models.PositiveIntegerField(_("average response time (ms)"), null=True, blank=True)
    p95_ms = models.PositiveIntegerField(
        _("95th percentile response time (ms)"), null=True, blank=True
    )

    class Meta:
        verbose_name = _("daily statistic")
        verbose_name_plural = _("daily statistics")
        ordering = ["-day"]
        constraints = [
            models.UniqueConstraint(fields=["monitor", "day"], name="dailystat_monitor_day"),
        ]

    def __str__(self) -> str:
        return f"{self.monitor_id} on {self.day}: {self.ok_count}/{self.total}"
