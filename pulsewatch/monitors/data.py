"""Monitors as plain data, for the REST API and YAML files (AGENTS.md 5.12), and
maintenance windows for the REST API.

What goes out are the settings of a monitor, but never the values of its custom headers.
What comes in is checked by the form of the monitor pages, so the same rules apply.
Settings that are left out keep their current value, or get the default of a new monitor.
"""

from collections.abc import Mapping
from typing import Any

from django import forms
from django.db import transaction
from django.utils.translation import gettext as _

from pulsewatch.accounts.models import User
from pulsewatch.notifications.models import NotificationChannel

from .forms import TYPE_FIELDS, MaintenanceWindowForm, MonitorDataForm
from .models import WEEKDAYS, MaintenanceWindow, Monitor
from .services import pause_monitor, resume_monitor

# In this order in the API and in YAML files. Which of them a monitor uses depends on its
# type, see forms.TYPE_FIELDS.
SETTINGS = (
    "name",
    "type",
    "url",
    "method",
    "expected_status",
    "keyword",
    "body",
    "host",
    "port",
    "cert_expiry_days",
    "record_type",
    "dns_server",
    "expected_answer",
    "interval_s",
    "timeout_s",
    "fail_threshold",
    "recover_threshold",
)
_FOR_EVERY_TYPE = frozenset(
    {"name", "type", "interval_s", "timeout_s", "fail_threshold", "recover_threshold"}
)
_TEXT = frozenset(
    {
        "name",
        "type",
        "url",
        "method",
        "keyword",
        "body",
        "host",
        "record_type",
        "dns_server",
        "expected_answer",
    }
)
# Besides the settings: the IDs of its channels, the custom headers (which only come in)
# and whether it is paused.
EXTRA = ("channels", "headers", "paused")


def settings_of(monitor: Monitor) -> dict[str, Any]:
    """The settings that the monitor's type uses."""
    used = _FOR_EVERY_TYPE | TYPE_FIELDS[monitor.type]
    values = {name: getattr(monitor, name) for name in SETTINGS if name in used}
    # Plain str instead of choices such as Monitor.Type.HTTP, which YAML cannot write.
    return {name: str(value) if isinstance(value, str) else value for name, value in values.items()}


def _type_problem(key: str, value: Any) -> str | None:
    """Check what the form cannot: the form would turn False into "False", for example."""
    if key in _TEXT:
        ok = isinstance(value, str)
        return None if ok else _("Enter text (in quotes, if it looks like a number or yes/no).")
    if key in SETTINGS:
        ok = (isinstance(value, int) and not isinstance(value, bool)) or (
            key == "port" and value is None
        )
        return None if ok else str(forms.IntegerField.default_error_messages["invalid"])
    if key == "channels":
        ok = isinstance(value, list) and all(
            isinstance(pk, int) and not isinstance(pk, bool) for pk in value
        )
        return None if ok else _("Enter a list of channel IDs.")
    if key == "headers":
        ok = isinstance(value, Mapping)
        return None if ok else _("Enter the headers as names with text values.")
    if key == "paused":
        return None if isinstance(value, bool) else _("Enter true or false.")
    return _("Unknown setting.")


class MonitorData:
    """New settings for one monitor, or for a new one, that are checked and then saved.

    `values` has the keys of SETTINGS and EXTRA. `errors` maps a key (or "__all__") to its
    problems.
    """

    def __init__(
        self, values: Mapping[str, Any], *, user: User, monitor: Monitor | None = None
    ) -> None:
        self.monitor = monitor
        self.problems: dict[str, list[str]] = {}
        self.paused: bool | None = None

        instance = monitor or Monitor()
        data: dict[str, Any] = {name: getattr(instance, name) for name in SETTINGS}
        if monitor is not None:
            channels = monitor.channels.all()  # type: ignore[attr-defined]
        else:
            # As on the page: a new monitor notifies every channel.
            channels = NotificationChannel.objects.filter(is_active=True)
        data["channels"] = list(channels.values_list("pk", flat=True))
        for key, value in values.items():
            problem = _type_problem(key, value)
            if problem:
                self.problems[key] = [problem]
            elif key == "paused":
                self.paused = value
            else:
                data[key] = value
        initial = {"headers": monitor.headers} if monitor and "headers" in data else None
        self.form = MonitorDataForm(data, instance=monitor, initial=initial, user=user)

    def is_valid(self) -> bool:
        return self.form.is_valid() and not self.problems

    @property
    def errors(self) -> dict[str, list[str]]:
        found = {
            key: [str(text) for text in messages] for key, messages in self.form.errors.items()
        }
        return {**found, **self.problems}

    @property
    def changes(self) -> list[str]:
        """The keys whose values would change. Call is_valid() first."""
        if self.monitor is None:
            return []
        used = _FOR_EVERY_TYPE | TYPE_FIELDS[self.form.cleaned_data["type"]] | {"channels"}
        changed = [key for key in (*SETTINGS, *EXTRA) if key in self.form.changed_data]
        if self.paused is not None and self.paused == self.monitor.is_active:
            changed.append("paused")
        return [key for key in changed if key in used or key == "paused"]

    @transaction.atomic
    def save(self) -> Monitor:
        monitor = self.form.save()
        if self.paused and monitor.is_active:
            pause_monitor(monitor)
        elif self.paused is False and not monitor.is_active:
            resume_monitor(monitor)
        return monitor


# The settings of a maintenance window in the API. Which of the times a window uses
# depends on `repeat`, see forms.REPEAT_FIELDS; it keeps the others.
WINDOW_SETTINGS = (
    "title",
    "repeat",
    "starts_at",
    "ends_at",
    "weekdays",
    "start_time",
    "end_time",
    "monitors",
)


def _window_type_problem(key: str, value: Any) -> str | None:
    if key in ("title", "repeat"):
        return None if isinstance(value, str) else _("Enter text.")
    if key in ("starts_at", "ends_at", "start_time", "end_time"):
        return None if value is None or isinstance(value, str) else _("Enter text.")
    if key == "weekdays":
        ok = isinstance(value, list) and all(isinstance(day, str) for day in value)
        return None if ok else _('Enter a list of days such as ["mon", "thu"].')
    if key == "monitors":
        ok = isinstance(value, list) and all(
            isinstance(pk, int) and not isinstance(pk, bool) for pk in value
        )
        return None if ok else _("Enter a list of monitor IDs.")
    return _("Unknown setting.")


class MaintenanceWindowData:
    """New settings for one maintenance window, or for a new one, checked by the form of
    the maintenance pages. `errors` maps a key (or "__all__") to its problems."""

    def __init__(
        self,
        values: Mapping[str, Any],
        *,
        user: User,
        window: MaintenanceWindow | None = None,
    ) -> None:
        self.problems: dict[str, list[str]] = {}
        instance = window or MaintenanceWindow(repeat=MaintenanceWindow.Repeat.ONCE)
        data: dict[str, Any] = {
            name: getattr(instance, name) for name in WINDOW_SETTINGS if name != "monitors"
        }
        data["weekdays"] = [WEEKDAYS[number] for number in instance.weekday_numbers]
        data["monitors"] = list(instance.monitors.values_list("pk", flat=True)) if window else []
        for key, value in values.items():
            problem = _window_type_problem(key, value)
            if problem:
                self.problems[key] = [problem]
            else:
                data[key] = value
        self.form = MaintenanceWindowForm(data, instance=window, user=user)

    def is_valid(self) -> bool:
        return self.form.is_valid() and not self.problems

    @property
    def errors(self) -> dict[str, list[str]]:
        found = {
            key: [str(text) for text in messages] for key, messages in self.form.errors.items()
        }
        return {**found, **self.problems}

    def save(self) -> MaintenanceWindow:
        window: MaintenanceWindow = self.form.save()
        return window
