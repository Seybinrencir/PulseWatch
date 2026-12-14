# ManyToManyField[Any, Any] exists only for mypy: keep annotations unevaluated (Python < 3.14).
from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models
from django.db.models import QuerySet
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from pulsewatch.monitors.models import Monitor


class StatusPage(models.Model):
    """Shows the state of chosen monitors to people without an account."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="status_pages",
        verbose_name=_("owner"),
    )
    title = models.CharField(_("title"), max_length=120)
    slug = models.SlugField(
        _("address"),
        max_length=60,
        unique=True,
        error_messages={"unique": _("Another status page already has this address.")},
    )
    is_public = models.BooleanField(_("public"), default=True)
    # SHA-256 of the token in the private link, see access.py. Empty: no link works.
    access_token_hash = models.CharField(max_length=64, blank=True, editable=False)
    monitors: models.ManyToManyField[Any, Any] = models.ManyToManyField(
        Monitor,
        through="StatusPageMonitor",
        related_name="status_pages",
        verbose_name=_("monitors"),
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("status page")
        verbose_name_plural = _("status pages")
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title

    def get_absolute_url(self) -> str:
        return reverse("status_page", args=[self.slug])

    def shown_monitors(self) -> QuerySet[Monitor]:
        return publishable(self.monitors.all())


class StatusPageMonitor(models.Model):
    """Link: `status_page` shows `monitor`."""

    status_page = models.ForeignKey(
        StatusPage, on_delete=models.CASCADE, verbose_name=_("status page")
    )
    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, verbose_name=_("monitor"))

    class Meta:
        verbose_name = _("status page monitor")
        verbose_name_plural = _("status page monitors")
        constraints = [
            models.UniqueConstraint(
                fields=["status_page", "monitor"], name="statuspagemonitor_unique"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.status_page_id} -> {self.monitor_id}"


def publishable(monitors: QuerySet[Monitor]) -> QuerySet[Monitor]:
    """The monitors a status page can show, by name, without their secrets.

    Certificate monitors are left out: they go down days before a certificate expires, and
    visitors would read that as an outage of a service that works.
    """
    return monitors.exclude(type=Monitor.Type.SSL).defer("headers").order_by("name")
