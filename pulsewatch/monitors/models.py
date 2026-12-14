import secrets
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from pulsewatch.core.fields import EncryptedJSONField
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


class Monitor(models.Model):
    class Type(models.TextChoices):
        HTTP = "http", _("HTTP(S)")
        KEYWORD = "keyword", _("HTTP(S) keyword")
        TCP = "tcp", _("TCP port")
        SSL = "ssl", _("SSL certificate")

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

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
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

    # TCP / SSL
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
        if errors:
            raise ValidationError(errors)

    @property
    def is_http(self) -> bool:
        return self.type in self.HTTP_TYPES

    @property
    def target(self) -> str:
        """What is checked, for display: the URL, or host:port for TCP and SSL monitors."""
        if self.is_http:
            return self.url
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
