# ManyToManyField[Any, Any] exists only for mypy: keep annotations unevaluated (Python < 3.14).
from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from pulsewatch.core.fields import EncryptedJSONField

MAX_ERROR_LENGTH = 300


class NotificationChannel(models.Model):
    """Where notifications go: a mailbox list, a webhook or a chat."""

    class Kind(models.TextChoices):
        EMAIL = "email", _("Email")
        WEBHOOK = "webhook", _("Webhook")
        TELEGRAM = "telegram", _("Telegram")
        DISCORD = "discord", _("Discord")
        SLACK = "slack", _("Slack")

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_channels",
        verbose_name=_("owner"),
    )
    kind = models.CharField(_("type"), max_length=16, choices=Kind.choices)
    name = models.CharField(_("name"), max_length=120)
    language = models.CharField(
        _("language"),
        max_length=8,
        choices=settings.LANGUAGES,
        default=settings.LANGUAGE_CODE,
        help_text=_("Language of the messages sent to this channel."),
    )
    # Fernet-encrypted; the keys depend on `kind`:
    #   email:    {"recipients": ["ops@example.com", ...]}
    #   webhook:  {"url": "https://...", "secret": "..." (optional)}
    #   telegram: {"bot_token": "123:ABC", "chat_id": "-100123"}
    #   discord, slack: {"webhook_url": "https://..."}
    config = EncryptedJSONField(_("configuration"), default=dict)
    is_active = models.BooleanField(_("active"), default=True)
    monitors: models.ManyToManyField[Any, Any] = models.ManyToManyField(
        "monitors.Monitor",
        through="MonitorChannel",
        related_name="channels",
        verbose_name=_("monitors"),
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("notification channel")
        verbose_name_plural = _("notification channels")
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class MonitorChannel(models.Model):
    """Link: incidents of `monitor` are sent to `channel`."""

    monitor = models.ForeignKey(
        "monitors.Monitor", on_delete=models.CASCADE, verbose_name=_("monitor")
    )
    channel = models.ForeignKey(
        NotificationChannel, on_delete=models.CASCADE, verbose_name=_("notification channel")
    )

    class Meta:
        verbose_name = _("monitor channel")
        verbose_name_plural = _("monitor channels")
        constraints = [
            models.UniqueConstraint(fields=["monitor", "channel"], name="monitorchannel_unique"),
        ]

    def __str__(self) -> str:
        return f"{self.monitor_id} -> {self.channel_id}"


class NotificationDelivery(models.Model):
    """Outbox row: one event of one incident for one channel (AGENTS.md 5.5).

    Written in the same transaction as the state change, sent later by a worker.
    `next_attempt_at` is the single source of truth for when to send it.
    """

    class Event(models.TextChoices):
        DOWN = "down", _("Down")
        UP = "up", _("Up")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        SENT = "sent", _("Sent")
        FAILED = "failed", _("Failed")

    channel = models.ForeignKey(
        NotificationChannel,
        on_delete=models.CASCADE,
        related_name="deliveries",
        verbose_name=_("notification channel"),
    )
    incident = models.ForeignKey(
        "incidents.Incident",
        on_delete=models.CASCADE,
        related_name="deliveries",
        verbose_name=_("incident"),
    )
    event = models.CharField(_("event"), max_length=16, choices=Event.choices)
    status = models.CharField(
        _("delivery status"), max_length=16, choices=Status.choices, default=Status.PENDING
    )
    attempts = models.PositiveSmallIntegerField(_("attempts"), default=0)
    next_attempt_at = models.DateTimeField(_("next attempt at"), default=timezone.now)
    # Short English text; never holds a bot token, webhook secret or request URL.
    last_error = models.CharField(_("last error"), max_length=MAX_ERROR_LENGTH, blank=True)
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)
    sent_at = models.DateTimeField(_("sent at"), null=True, blank=True)

    class Meta:
        verbose_name = _("notification delivery")
        verbose_name_plural = _("notification deliveries")
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["next_attempt_at"],
                condition=models.Q(status="pending"),
                name="delivery_due_idx",
            ),
        ]
        constraints = [
            # One "down" and one "up" message per incident and channel.
            models.UniqueConstraint(
                fields=["incident", "channel", "event"], name="delivery_once_per_event"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event} of incident {self.incident_id} -> {self.channel_id}: {self.status}"
