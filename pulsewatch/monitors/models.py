# ManyToManyField[Any, Any] exists only for mypy: keep annotations unevaluated (Python < 3.14).
from __future__ import annotations

import ipaddress
import secrets
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.dates import WEEKDAYS_ABBR
from django.utils.formats import date_format, time_format
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from pulsewatch.core.fields import EncryptedJSONField
from pulsewatch.engine.dns import normalize_answer
from pulsewatch.engine.netguard import normalize_host

MIN_INTERVAL_S = 30
MAX_TIMEOUT_S = 60
DEFAULT_SSL_PORT = 443


def validate_host(value: str) -> None:
    try:
        normalize_host(value)
    except ValueError:
        raise ValidationError(
            _("Enter only a host name or an IP address, e.g. example.com."), code="invalid_host"
        ) from None


def validate_ip(value: str) -> None:
    try:
        ipaddress.ip_address(value.strip())
    except ValueError:
        raise ValidationError(_("Enter an IP address, e.g. 9.9.9.9."), code="invalid_ip") from None


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


# What an expected answer of each record type must look like, see engine/dns.py.
EXPECTED_ANSWER_HINTS = {
    "A": _("Enter an IPv4 address, e.g. 93.184.216.34."),
    "AAAA": _("Enter an IPv6 address, e.g. 2001:db8::1."),
    "CNAME": _("Enter a host name, e.g. www.example.com."),
    "MX": _("Enter a host name, with or without its preference: 10 mail.example.com."),
    "NS": _("Enter a host name, e.g. ns1.example.com."),
    "TXT": _("Enter the text of the record."),
}


class Monitor(models.Model):
    class Type(models.TextChoices):
        HTTP = "http", _("HTTP(S)")
        KEYWORD = "keyword", _("HTTP(S) keyword")
        TCP = "tcp", _("TCP port")
        SSL = "ssl", _("SSL certificate")
        DNS = "dns", _("DNS record")

    HTTP_TYPES = frozenset({Type.HTTP, Type.KEYWORD})

    class State(models.TextChoices):
        UNKNOWN = "unknown", _("Unknown")
        UP = "up", _("Up")
        DOWN = "down", _("Down")
        PAUSED = "paused", _("Paused")

    class Method(models.TextChoices):
        GET = "GET", "GET"
        HEAD = "HEAD", "HEAD"
        POST = "POST", "POST"

    # The engine's RECORD_TYPES; tests/test_monitor_model.py keeps them the same.
    class RecordType(models.TextChoices):
        A = "A", "A"
        AAAA = "AAAA", "AAAA"
        CNAME = "CNAME", "CNAME"
        MX = "MX", "MX"
        NS = "NS", "NS"
        TXT = "TXT", "TXT"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="monitors",
        verbose_name=_("owner"),
    )
    name = models.CharField(_("name"), max_length=120)
    type = models.CharField(_("type"), max_length=16, choices=Type.choices, default=Type.HTTP)

    # HTTP(S) / keyword
    url = models.URLField(_("URL"), max_length=2048, blank=True)
    method = models.CharField(_("method"), max_length=8, choices=Method.choices, default="GET")
    body = models.TextField(_("request body"), blank=True)
    expected_status = models.PositiveSmallIntegerField(
        _("expected status code"),
        default=200,
        validators=[MinValueValidator(100), MaxValueValidator(599)],
    )
    keyword = models.CharField(_("keyword"), max_length=255, blank=True)
    # {"Header-Name": "value"}; Fernet-encrypted because it often holds API keys.
    headers = EncryptedJSONField(_("custom headers"), default=dict, blank=True)

    # TCP / SSL / DNS (the name that is looked up)
    host = models.CharField(_("host"), max_length=255, blank=True, validators=[validate_host])
    port = models.PositiveIntegerField(
        _("port"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(65535)],
    )

    # SSL
    cert_expiry_days = models.PositiveSmallIntegerField(
        _("warn before expiry (days)"),
        default=14,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )
    # What the last check saw, empty without a trusted certificate. Written by the check loop.
    cert_expires_at = models.DateTimeField(
        _("certificate expires at"), null=True, blank=True, editable=False
    )

    # DNS
    record_type = models.CharField(
        _("record type"), max_length=8, choices=RecordType.choices, default=RecordType.A
    )
    # Empty: the DNS servers of the system that PulseWatch runs on.
    dns_server = models.CharField(
        _("DNS server"), max_length=64, blank=True, validators=[validate_ip]
    )
    expected_answer = models.CharField(_("expected answer"), max_length=1024, blank=True)

    # Scheduling
    interval_s = models.PositiveIntegerField(
        _("check interval (seconds)"),
        default=60,
        validators=[MinValueValidator(MIN_INTERVAL_S)],
    )
    timeout_s = models.PositiveSmallIntegerField(
        _("timeout (seconds)"),
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_TIMEOUT_S)],
    )
    next_check_at = models.DateTimeField(_("next check at"), null=True, blank=True)
    last_checked_at = models.DateTimeField(_("last checked at"), null=True, blank=True)
    is_active = models.BooleanField(_("active"), default=True)

    # Incident thresholds and state
    fail_threshold = models.PositiveSmallIntegerField(
        _("failures before down"), default=3, validators=[MinValueValidator(1)]
    )
    recover_threshold = models.PositiveSmallIntegerField(
        _("successes before up"), default=1, validators=[MinValueValidator(1)]
    )
    consecutive_failures = models.PositiveIntegerField(default=0, editable=False)
    consecutive_successes = models.PositiveIntegerField(default=0, editable=False)
    state = models.CharField(
        _("state"), max_length=16, choices=State.choices, default=State.UNKNOWN, editable=False
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Not stored: views that show the state set it from maintenance.py.
    in_maintenance = False

    class Meta:
        verbose_name = _("monitor")
        verbose_name_plural = _("monitors")
        ordering = ["name"]
        indexes = [
            models.Index(fields=["is_active", "next_check_at"], name="monitor_due_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(interval_s__gte=MIN_INTERVAL_S),
                name="monitor_interval_min_30s",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Spread first checks across the interval so new monitors do not all fire at once.
        if self.next_check_at is None:
            jitter = secrets.randbelow(max(self.interval_s, 1))
            self.next_check_at = timezone.now() + timedelta(seconds=jitter)
        super().save(*args, **kwargs)

    def clean(self) -> None:
        errors: dict[str, Any] = {}
        if self.is_http and not self.url:
            errors["url"] = _("A URL is required for HTTP monitors.")
        if self.type == self.Type.KEYWORD and not self.keyword:
            errors["keyword"] = _("A keyword is required for keyword monitors.")
        if not self.is_http and not self.host:
            errors["host"] = _("A host is required for this monitor type.")
        if self.type == self.Type.TCP and not self.port:
            errors["port"] = _("A port is required for TCP monitors.")
        if self.type == self.Type.SSL and not self.port:
            self.port = DEFAULT_SSL_PORT
        if self.type == self.Type.DNS:
            errors.update(self._clean_dns())
        if errors:
            raise ValidationError(errors)

    def _clean_dns(self) -> dict[str, Any]:
        errors: dict[str, Any] = {}
        if self.host and _is_ip(self.host):
            errors["host"] = _("Enter the domain name to look up, not an IP address.")
        if self.dns_server and _is_ip(self.dns_server.strip()):
            self.dns_server = str(ipaddress.ip_address(self.dns_server.strip()))
        if self.expected_answer:
            try:
                normalize_answer(self.record_type, self.expected_answer)
            except ValueError:
                hint = EXPECTED_ANSWER_HINTS.get(self.record_type)
                if hint is not None:  # an unknown type has an error of its own
                    errors["expected_answer"] = hint
        return errors

    @property
    def is_http(self) -> bool:
        return self.type in self.HTTP_TYPES

    @property
    def target(self) -> str:
        """What is checked, for display: the URL, host:port for TCP and SSL monitors, and
        the name and record type for DNS monitors, as dig writes them."""
        if self.is_http:
            return self.url
        if self.type == self.Type.DNS:
            server = f" @{self.dns_server}" if self.dns_server else ""
            return f"{self.host} {self.record_type}{server}"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    @property
    def cert_days_left(self) -> int | None:
        """Full days until the certificate expires, negative once it has."""
        if self.cert_expires_at is None:
            return None
        return (self.cert_expires_at - timezone.now()).days

    @property
    def header_names(self) -> list[str]:
        """Names of the custom headers; their values are secrets and stay out of the UI."""
        return sorted(self.headers or {})


# Weekdays as the API and the database write them, in the order of date.weekday().
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# Between the start and the end of a span of time.
DASH = "\u2013"  # en dash


class MaintenanceWindow(models.Model):
    """Planned work: its monitors are not checked meanwhile, see maintenance.py.

    A window happens once, from `starts_at` to `ends_at`, or every week on `weekdays` from
    `start_time` to `end_time` in TIME_ZONE. An end time before the start time is on the
    next day. The fields of the other kind are kept but not used.
    """

    class Repeat(models.TextChoices):
        ONCE = "once", _("Once")
        WEEKLY = "weekly", _("Every week")

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="maintenance_windows",
        verbose_name=_("owner"),
    )
    title = models.CharField(
        _("title"),
        max_length=120,
        help_text=_("Status pages show it to their visitors, for example “Database upgrade”."),
    )
    monitors: models.ManyToManyField[Any, Any] = models.ManyToManyField(
        Monitor,
        related_name="maintenance_windows",
        verbose_name=_("monitors"),
        blank=True,
    )
    repeat = models.CharField(
        _("repeat"), max_length=8, choices=Repeat.choices, default=Repeat.ONCE
    )
    # Once
    starts_at = models.DateTimeField(_("starts at"), null=True, blank=True)
    ends_at = models.DateTimeField(_("ends at"), null=True, blank=True)
    # Every week: "mon,thu"
    weekdays = models.CharField(_("weekdays"), max_length=27, blank=True)
    start_time = models.TimeField(_("start time"), null=True, blank=True)
    end_time = models.TimeField(_("end time"), null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("maintenance window")
        verbose_name_plural = _("maintenance windows")
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title

    def clean(self) -> None:
        errors: dict[str, Any] = {}
        if self.repeat == self.Repeat.ONCE:
            for name in ("starts_at", "ends_at"):
                if getattr(self, name) is None:
                    errors[name] = _("This field is required.")
            if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
                errors["ends_at"] = _("The end must be after the start.")
        elif self.repeat == self.Repeat.WEEKLY:
            if not self.weekday_numbers:
                errors["weekdays"] = _("Choose at least one day.")
            for name in ("start_time", "end_time"):
                value = getattr(self, name)
                if value is None:
                    errors[name] = _("This field is required.")
                else:  # whole minutes, as the page shows them
                    setattr(self, name, value.replace(second=0, microsecond=0))
            if self.start_time is not None and self.start_time == self.end_time:
                errors["end_time"] = _("The end must differ from the start.")
        if errors:
            raise ValidationError(errors)

    @property
    def weekday_numbers(self) -> list[int]:
        """The days of a weekly window as numbers of date.weekday(): Monday is 0."""
        days = {day.strip() for day in self.weekdays.split(",")}
        return [number for number, day in enumerate(WEEKDAYS) if day in days]

    @property
    def schedule(self) -> str:
        """When the window is, in the current language: "Every Mon, Thu, 22:00-23:00"."""
        if self.repeat == self.Repeat.WEEKLY:
            if self.start_time is None or self.end_time is None:
                return ""
            times = f"{time_format(self.start_time)}{DASH}{time_format(self.end_time)}"
            numbers = self.weekday_numbers
            if len(numbers) == len(WEEKDAYS):
                return gettext("Every day, %(times)s") % {"times": times}
            days = ", ".join(str(WEEKDAYS_ABBR[number]) for number in numbers)
            return gettext("Every %(days)s, %(times)s") % {"days": days, "times": times}
        if self.starts_at is None or self.ends_at is None:
            return ""
        return format_span(self.starts_at, self.ends_at)


def format_span(start: datetime, end: datetime) -> str:
    """Two points in time in TIME_ZONE, the second without its date if it is the same day."""
    start, end = timezone.localtime(start), timezone.localtime(end)
    first = date_format(start, "SHORT_DATETIME_FORMAT")
    if start.date() == end.date():
        return f"{first}{DASH}{time_format(end)}"
    return f"{first} {DASH} {date_format(end, 'SHORT_DATETIME_FORMAT')}"
