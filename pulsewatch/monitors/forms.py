# django-stubs generics such as models.Field[Any, Any] exist only for mypy; annotations
# must stay unevaluated or the import fails on Python < 3.14.
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from django import forms
from django.db import models
from django.utils import timezone
from django.utils.dates import WEEKDAYS as WEEKDAY_NAMES
from django.utils.translation import gettext_lazy as _

from pulsewatch.accounts.models import User
from pulsewatch.notifications.models import NotificationChannel

from .models import WEEKDAYS, MaintenanceWindow, Monitor

MAX_HEADERS = 20
MAX_HEADER_VALUE_LENGTH = 4096
# The largest YAML file that an import reads, see transfer.py.
MAX_IMPORT_BYTES = 1_000_000
# RFC 9110 token characters.
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
# Set by PulseWatch itself; a user value would be ignored or break the request.
RESERVED_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "accept-encoding", "connection"}
)

# The form has the fields of every type. The page hides the ones the chosen type does not
# use (data-show-when-type in the template), and whatever was sent for them is ignored.
# `headers` is the field of MonitorDataForm.
_HTTP_FIELDS = {
    "url",
    "method",
    "expected_status",
    "body",
    "headers_text",
    "clear_headers",
    "headers",
}
TYPE_FIELDS: dict[str, set[str]] = {
    Monitor.Type.HTTP: _HTTP_FIELDS,
    Monitor.Type.KEYWORD: _HTTP_FIELDS | {"keyword"},
    Monitor.Type.TCP: {"host", "port"},
    Monitor.Type.SSL: {"host", "port", "cert_expiry_days"},
    Monitor.Type.DNS: {"host", "record_type", "dns_server", "expected_answer"},
}


def _header_problem(name: str, value: str) -> str | None:
    """What is wrong with one custom header, if anything."""
    if not _HEADER_NAME.match(name):
        return _("“%(name)s” is not a valid header name.") % {"name": name}
    if name.lower() in RESERVED_HEADERS:
        return _("The %(name)s header is set by PulseWatch.") % {"name": name}
    if len(value) > MAX_HEADER_VALUE_LENGTH:
        return _("The value of %(name)s is too long.") % {"name": name}
    return None


def parse_headers(text: str) -> dict[str, str]:
    """Parse "Name: value" lines into a dict. Raises ValidationError with every problem."""
    headers: dict[str, str] = {}
    errors: list[str] = []
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        name, separator, value = line.partition(":")
        name, value = name.strip(), value.strip()
        problem = _header_problem(name, value) if separator and name else None
        if not separator or not name:
            errors.append(_('Line %(line)d: use the form "Name: value".') % {"line": number})
        elif problem:
            errors.append(_("Line %(line)d: %(problem)s") % {"line": number, "problem": problem})
        else:
            headers[name] = value
    if len(headers) > MAX_HEADERS:
        errors.append(_("At most %(count)d headers are allowed.") % {"count": MAX_HEADERS})
    if errors:
        raise forms.ValidationError(errors)
    return headers


def check_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Check custom headers given as names and values, as in parse_headers."""
    errors: list[str] = []
    for name, value in headers.items():
        if "\n" in value or "\r" in value:
            errors.append(_("The value of %(name)s must be on one line.") % {"name": name})
        elif problem := _header_problem(name, value.strip()):
            errors.append(problem)
    if len(headers) > MAX_HEADERS:
        errors.append(_("At most %(count)d headers are allowed.") % {"count": MAX_HEADERS})
    if errors:
        raise forms.ValidationError(errors)
    return {name: value.strip() for name, value in headers.items()}


def _formfield(field: models.Field[Any, Any], **kwargs: Any) -> forms.Field | None:
    # "example.com" typed without a scheme becomes https://example.com.
    if isinstance(field, models.URLField):
        kwargs["assume_scheme"] = "https"
    return field.formfield(**kwargs)


def _check_scheme(url: str) -> None:
    if url and urlsplit(url).scheme.lower() not in ("http", "https"):
        raise forms.ValidationError(_("Only http:// and https:// URLs can be monitored."))


class ChannelChoiceField(forms.ModelMultipleChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: NotificationChannel) -> str:
        label = f"{obj.name} · {obj.get_kind_display()}"
        return label if obj.is_active else _("%(channel)s (off)") % {"channel": label}


class MonitorForm(forms.ModelForm):  # type: ignore[type-arg]
    headers_text = forms.CharField(
        label=_("Custom headers"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false", "autocomplete": "off"}),
        help_text=_('One per line, e.g. "Authorization: Bearer …". Stored encrypted.'),
    )
    clear_headers = forms.BooleanField(label=_("Remove all custom headers"), required=False)
    channels = ChannelChoiceField(
        label=_("Notify when it goes down or recovers"),
        queryset=NotificationChannel.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = Monitor
        formfield_callback = _formfield
        fields = [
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
        ]
        widgets = {
            "url": forms.URLInput(attrs={"placeholder": "https://example.com/health"}),
            "body": forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}),
            "host": forms.TextInput(
                attrs={"placeholder": "example.com", "spellcheck": "false", "autocomplete": "off"}
            ),
            "dns_server": forms.TextInput(attrs={"spellcheck": "false", "autocomplete": "off"}),
            "expected_answer": forms.TextInput(
                attrs={"spellcheck": "false", "autocomplete": "off"}
            ),
        }
        help_texts = {
            "keyword": _("The check fails when this text is missing (case-sensitive)."),
            "body": _("Sent only with POST requests."),
            "host": _("A host name or an IP address. For DNS records, the name to look up."),
            "port": _("For SSL certificates, empty means 443."),
            "cert_expiry_days": _(
                "The check fails when the certificate expires in fewer days than this."
            ),
            "dns_server": _(
                "The IP address of the DNS server to ask. Empty: the DNS servers of the system "
                "that PulseWatch runs on."
            ),
            "expected_answer": _(
                "Optional. The check fails unless one of the records is this value."
            ),
            "interval_s": _("At least 30 seconds."),
        }

    def __init__(self, *args: Any, user: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        channels = NotificationChannel.objects.defer("config").order_by("name")
        self.fields["channels"].queryset = channels  # type: ignore[attr-defined]
        if self.instance.pk is None:
            self.instance.owner = user
            # A new monitor notifies every channel unless told otherwise.
            self.initial["channels"] = channels.filter(is_active=True)
        else:
            self.initial["channels"] = self.instance.channels.defer("config")
        self.fields["name"].widget.attrs["autofocus"] = True
        current = self.instance.headers if self.instance.pk else None
        if current:
            # Values are secrets: show only the names, never echo values back.
            self.fields["headers_text"].help_text = _(
                "Currently set: %(names)s. Leave empty to keep them; anything entered "
                "here replaces them."
            ) % {"names": ", ".join(sorted(current))}
        else:
            del self.fields["clear_headers"]

    def clean_url(self) -> str:
        url: str = self.cleaned_data["url"]
        _check_scheme(url)
        return url

    def clean_headers_text(self) -> dict[str, str] | None:
        text: str = self.cleaned_data.get("headers_text", "")
        if not text.strip():
            return None  # keep the current headers
        return parse_headers(text)

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        self._ignore_fields_of_other_types(cleaned)
        interval, timeout = cleaned.get("interval_s"), cleaned.get("timeout_s")
        if interval is not None and timeout is not None and timeout >= interval:
            self.add_error("timeout_s", _("The timeout must be shorter than the interval."))
        if cleaned.get("clear_headers") and cleaned.get("headers_text"):
            self.add_error(
                "headers_text", _("Either remove the headers or enter new ones, not both.")
            )
        return cleaned

    def _ignore_fields_of_other_types(self, cleaned: dict[str, Any]) -> None:
        """Drop their input and their errors, which would point at a hidden field.

        A saved monitor keeps the values it has, so switching the type back loses nothing.
        """
        used = TYPE_FIELDS.get(cleaned.get("type", ""))
        if used is None:
            return  # no valid type: that error is shown instead
        for name in set().union(*TYPE_FIELDS.values()) - used:
            cleaned.pop(name, None)
            self.errors.pop(name, None)

    def save(self, commit: bool = True) -> Monitor:
        monitor: Monitor = super().save(commit=False)
        new_headers = self.cleaned_data.get("headers_text")
        if self.cleaned_data.get("clear_headers"):
            monitor.headers = {}
        elif new_headers is not None:
            monitor.headers = new_headers
        if "interval_s" in self.changed_data and monitor.next_check_at is not None:
            # A shorter interval should not wait out the old, longer one.
            soonest = timezone.now() + timedelta(seconds=monitor.interval_s)
            monitor.next_check_at = min(monitor.next_check_at, soonest)
        saved_fields = [*self.Meta.fields, "headers", "next_check_at", "updated_at"]
        if not {"type", "host", "port"}.isdisjoint(self.changed_data):
            monitor.cert_expires_at = None  # that was the old server's certificate
            saved_fields.append("cert_expires_at")
        if commit:
            if monitor.pk is None:
                monitor.save()
            else:
                # Only the edited fields: state, counters and last_checked_at belong to
                # the check loop, which may have changed them while the form was open.
                monitor.save(update_fields=saved_fields)
            monitor.channels.set(self.cleaned_data["channels"])  # type: ignore[attr-defined]
        return monitor


class HeadersField(forms.Field):
    """Custom headers as names and values. None (nothing given) keeps the current ones."""

    def to_python(self, value: Any) -> dict[str, str] | None:
        if value is None:
            return None
        if not isinstance(value, Mapping) or not all(
            isinstance(name, str) and isinstance(text, str) for name, text in value.items()
        ):
            raise forms.ValidationError(
                _("Enter the headers as names with text values."), code="invalid"
            )
        return dict(value)

    def validate(self, value: Any) -> None:
        pass  # an empty mapping is a value: it removes all headers

    def has_changed(self, initial: Any, data: Any) -> bool:
        return data is not None and dict(initial or {}) != data


class MonitorDataForm(MonitorForm):
    """MonitorForm for data that does not come from a browser: the API and YAML files.

    The data is a dict of Python values, prepared by monitors/data.py. Custom headers are a
    mapping instead of lines of text: {} removes them, None keeps them.
    """

    headers = HeadersField(required=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name in ("headers_text", "clear_headers"):
            self.fields.pop(name, None)

    def clean_headers(self) -> dict[str, str] | None:
        headers: dict[str, str] | None = self.cleaned_data.get("headers")
        return None if headers is None else check_headers(headers)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()  # drops the headers of a monitor that is not HTTP(S)
        headers = cleaned.pop("headers", None)
        if headers == {}:
            cleaned["clear_headers"] = True
        elif headers:
            cleaned["headers_text"] = headers  # what MonitorForm.save() takes from the text
        return cleaned


class ImportForm(forms.Form):
    """Import, step 1: a file, which is shown. Step 2: its text again, which is saved."""

    file = forms.FileField(
        label=_("YAML file"),
        required=False,
        widget=forms.FileInput(attrs={"accept": ".yaml,.yml"}),
    )
    content = forms.CharField(required=False, strip=False, widget=forms.HiddenInput)

    def clean_file(self) -> Any:
        upload = self.cleaned_data.get("file")
        if upload and upload.size > MAX_IMPORT_BYTES:
            raise forms.ValidationError(_("The file is larger than 1 MB."))
        return upload

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        upload = cleaned.get("file")
        if upload:
            try:
                cleaned["content"] = upload.read().decode("utf-8-sig")
            except UnicodeDecodeError:
                self.add_error("file", _("The file is not UTF-8 text."))
        elif not cleaned.get("content") and "file" not in self.errors:
            self.add_error("file", _("Choose a file."))
        # Browsers send line breaks of form fields as CR LF.
        cleaned["content"] = cleaned.get("content", "").replace("\r\n", "\n")
        return cleaned

    @property
    def is_upload(self) -> bool:
        return bool(self.cleaned_data.get("file"))


class FirstMonitorForm(forms.ModelForm):  # type: ignore[type-arg]
    """For the first-run wizard: only the address; the rest keeps its default."""

    class Meta:
        model = Monitor
        formfield_callback = _formfield
        fields = ["url", "name"]
        widgets = {
            "url": forms.URLInput(attrs={"placeholder": "https://example.com", "autofocus": True}),
        }
        help_texts = {"name": _("If this is empty, the host name is used.")}

    def __init__(self, *args: Any, user: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.instance.owner = user
        self.fields["url"].required = True
        self.fields["name"].required = False

    def clean_url(self) -> str:
        url: str = self.cleaned_data["url"]
        _check_scheme(url)
        return url

    def clean_name(self) -> str:
        host = urlsplit(self.cleaned_data.get("url", "")).hostname or ""
        return self.cleaned_data["name"] or host[:120]

    def save(self, commit: bool = True) -> Monitor:
        monitor: Monitor = super().save(commit)
        if commit:
            # As in the full form: a new monitor notifies every channel.
            monitor.channels.set(  # type: ignore[attr-defined]
                NotificationChannel.objects.filter(is_active=True)
            )
        return monitor


class MonitorChoiceField(forms.ModelMultipleChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Monitor) -> str:
        return f"{obj.name} · {obj.get_type_display()}"


# The fields that only one kind of window uses; the page hides those of the other kind.
REPEAT_FIELDS: dict[str, set[str]] = {
    MaintenanceWindow.Repeat.ONCE: {"starts_at", "ends_at"},
    MaintenanceWindow.Repeat.WEEKLY: {"weekdays", "start_time", "end_time"},
}


class MaintenanceWindowForm(forms.ModelForm):  # type: ignore[type-arg]
    weekdays = forms.MultipleChoiceField(
        label=_("Days"),
        choices=[(day, WEEKDAY_NAMES[number]) for number, day in enumerate(WEEKDAYS)],
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("The days on which it starts."),
    )
    monitors = MonitorChoiceField(
        label=_("Monitors"),
        queryset=Monitor.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_(
            "They are not checked during the window, so they cannot go down and send no "
            "notification. The time does not count against their uptime."
        ),
    )

    class Meta:
        model = MaintenanceWindow
        fields = [
            "title",
            "repeat",
            "starts_at",
            "ends_at",
            "weekdays",
            "start_time",
            "end_time",
            "monitors",
        ]
        labels = {
            "repeat": _("When"),
            "starts_at": _("Start"),
            "ends_at": _("End"),
            "start_time": _("From"),
            "end_time": _("Until"),
        }
        help_texts = {"end_time": _("An earlier time than the start is on the next day.")}
        widgets = {
            "repeat": forms.RadioSelect,
            "starts_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "ends_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "end_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }

    def __init__(self, *args: Any, user: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["title"].widget.attrs["autofocus"] = True
        self.fields["monitors"].queryset = Monitor.objects.defer("headers").order_by("name")  # type: ignore[attr-defined]
        if self.instance.pk is None:
            self.instance.owner = user
        else:
            self.initial["weekdays"] = [day for day in self.instance.weekdays.split(",") if day]

    def clean_weekdays(self) -> str:
        chosen = set(self.cleaned_data.get("weekdays") or [])
        return ",".join(day for day in WEEKDAYS if day in chosen)

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        # Drop the input and the errors of the hidden fields; the window keeps their values.
        used = REPEAT_FIELDS.get(cleaned.get("repeat", ""))
        if used is not None:
            for name in set().union(*REPEAT_FIELDS.values()) - used:
                cleaned.pop(name, None)
                self.errors.pop(name, None)
        if "monitors" in cleaned and not cleaned["monitors"]:
            self.add_error("monitors", _("Choose at least one monitor."))
        return cleaned
