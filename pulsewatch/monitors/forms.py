# django-stubs generics such as models.Field[Any, Any] exist only for mypy; annotations
# must stay unevaluated or the import fails on Python < 3.14.
from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from django import forms
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from pulsewatch.accounts.models import User
from pulsewatch.notifications.models import NotificationChannel

from .models import Monitor

MAX_HEADERS = 20
MAX_HEADER_VALUE_LENGTH = 4096
# RFC 9110 token characters.
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
# Set by PulseWatch itself; a user value would be ignored or break the request.
RESERVED_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "accept-encoding", "connection"}
)

# Monitor types that can be created in this version (TCP/SSL arrive in v0.2).
AVAILABLE_TYPES = (Monitor.Type.HTTP, Monitor.Type.KEYWORD)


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
        if not separator or not name:
            errors.append(_('Line %(line)d: use the form "Name: value".') % {"line": number})
        elif not _HEADER_NAME.match(name):
            errors.append(
                _("Line %(line)d: “%(name)s” is not a valid header name.")
                % {"line": number, "name": name}
            )
        elif name.lower() in RESERVED_HEADERS:
            errors.append(
                _("Line %(line)d: the %(name)s header is set by PulseWatch.")
                % {"line": number, "name": name}
            )
        elif len(value) > MAX_HEADER_VALUE_LENGTH:
            errors.append(_("Line %(line)d: the value is too long.") % {"line": number})
        else:
            headers[name] = value
    if len(headers) > MAX_HEADERS:
        errors.append(_("At most %(count)d headers are allowed.") % {"count": MAX_HEADERS})
    if errors:
        raise forms.ValidationError(errors)
    return headers


def _formfield(field: models.Field[Any, Any], **kwargs: Any) -> forms.Field | None:
    # "example.com" typed without a scheme becomes https://example.com.
    if isinstance(field, models.URLField):
        kwargs["assume_scheme"] = "https"
    return field.formfield(**kwargs)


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
            "interval_s",
            "timeout_s",
            "fail_threshold",
            "recover_threshold",
        ]
        widgets = {
            "url": forms.URLInput(attrs={"placeholder": "https://example.com/health"}),
            "body": forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}),
        }
        help_texts = {
            "keyword": _("The check fails when this text is missing (case-sensitive)."),
            "body": _("Sent only with POST requests."),
            "interval_s": _("At least 30 seconds."),
        }

    def __init__(self, *args: Any, owner: User, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.instance.owner = owner
        channels = NotificationChannel.objects.filter(owner=owner).defer("config").order_by("name")
        self.fields["channels"].queryset = channels  # type: ignore[attr-defined]
        if self.instance.pk is None:
            # A new monitor notifies every channel unless told otherwise.
            self.initial["channels"] = channels.filter(is_active=True)
        else:
            self.initial["channels"] = self.instance.channels.defer("config")
        type_field = self.fields["type"]
        type_field.choices = [  # type: ignore[attr-defined]
            (value, label) for value, label in Monitor.Type.choices if value in AVAILABLE_TYPES
        ]
        self.fields["url"].required = True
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
        if urlsplit(url).scheme.lower() not in ("http", "https"):
            raise forms.ValidationError(_("Only http:// and https:// URLs can be monitored."))
        return url

    def clean_headers_text(self) -> dict[str, str] | None:
        text: str = self.cleaned_data.get("headers_text", "")
        if not text.strip():
            return None  # keep the current headers
        return parse_headers(text)

    def clean(self) -> dict[str, Any]:
        cleaned: dict[str, Any] = super().clean() or {}
        interval, timeout = cleaned.get("interval_s"), cleaned.get("timeout_s")
        if interval is not None and timeout is not None and timeout >= interval:
            self.add_error("timeout_s", _("The timeout must be shorter than the interval."))
        if cleaned.get("clear_headers") and cleaned.get("headers_text"):
            self.add_error(
                "headers_text", _("Either remove the headers or enter new ones, not both.")
            )
        return cleaned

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
        if commit:
            if monitor.pk is None:
                monitor.save()
            else:
                # Only the edited fields: state, counters and last_checked_at belong to
                # the check loop, which may have changed them while the form was open.
                monitor.save(
                    update_fields=[*self.Meta.fields, "headers", "next_check_at", "updated_at"]
                )
            monitor.channels.set(self.cleaned_data["channels"])  # type: ignore[attr-defined]
        return monitor
