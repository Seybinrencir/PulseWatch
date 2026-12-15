"""Monitors as a YAML file: export all of them, import them again (AGENTS.md 5.12).

The file holds the settings of every monitor and the names of its channels. It holds no
secrets: the values of custom headers are not exported, and channels are only named, never
exported themselves. An import may set headers, though.

An import adds the monitors of the file and changes those that exist already, matched by
name. It never deletes a monitor. Nothing is saved unless every entry is valid.
"""

import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import yaml
from django.db import transaction
from django.utils.translation import gettext as _

from pulsewatch.accounts.models import User
from pulsewatch.notifications.models import MonitorChannel, NotificationChannel

from .data import MonitorData, settings_of
from .forms import MAX_IMPORT_BYTES
from .models import Monitor

VERSION = 1
MAX_MONITORS = 500
CONTENT_TYPE = "application/yaml; charset=utf-8"
FILENAME = "pulsewatch-monitors.yaml"


def export_yaml() -> str:
    """Every monitor, by name, with the names of its channels."""
    names = dict(NotificationChannel.objects.values_list("pk", "name"))
    channels: dict[int, list[str]] = defaultdict(list)
    for monitor_id, channel_id in MonitorChannel.objects.values_list("monitor_id", "channel_id"):
        channels[monitor_id].append(names[channel_id])

    entries = []
    for monitor in Monitor.objects.defer("headers").order_by("name", "pk"):
        entry = settings_of(monitor)
        for optional in ("body", "dns_server", "expected_answer"):
            if not entry.get(optional):
                entry.pop(optional, None)
        entry["paused"] = not monitor.is_active
        entry["channels"] = sorted(channels[monitor.pk])
        entries.append(entry)
    document = {"version": VERSION, "monitors": entries}
    # safe_dump quotes text that YAML would read as something else, such as "no" or "007".
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=1000)


@dataclass
class Entry:
    """One monitor of the file and what the import does with it."""

    name: str
    action: str = "add"  # add, change, keep or error
    changes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    data: MonitorData | None = None


@dataclass
class Plan:
    """What an import would do. `errors` are about the file as a whole."""

    entries: list[Entry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not any(entry.errors for entry in self.entries)

    def count(self, action: str) -> int:
        return sum(entry.action == action for entry in self.entries)


def plan_import(content: str | bytes, user: User) -> Plan:
    """Read the file and check every entry. Nothing is saved, see apply_import()."""
    monitors, errors = _read(content)
    if errors:
        return Plan(errors=errors)
    return Plan(entries=list(_entries(monitors, user)))


@transaction.atomic
def apply_import(plan: Plan) -> None:
    """Save what plan_import() found, all or nothing. Run both in one transaction."""
    if not plan.ok:
        raise ValueError("The import has errors.")
    for entry in plan.entries:
        if entry.data is not None and entry.action != "keep":
            entry.data.save()


def _read(content: str | bytes) -> tuple[list[Any], list[str]]:
    """The entries of the file, or the reasons why it cannot be read."""
    size = len(content if isinstance(content, bytes) else content.encode())
    if size > MAX_IMPORT_BYTES:
        return [], [_("The file is larger than 1 MB.")]
    try:
        text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
    except UnicodeDecodeError:
        return [], [_("The file is not UTF-8 text.")]
    try:
        document = yaml.safe_load(text)
        # Fails on lone surrogates ("\ud800"), which no database can store.
        json.dumps(document, ensure_ascii=False, default=str).encode()
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        if mark is None:
            return [], [_("This is not a valid YAML file.")]
        return [], [
            _("This is not a valid YAML file. The first problem is in line %(line)d.")
            % {"line": mark.line + 1}
        ]
    except (ValueError, RecursionError):  # RecursionError: nested too deeply
        return [], [_("This is not a valid YAML file.")]

    if not isinstance(document, dict) or not isinstance(document.get("monitors"), list):
        return [], [_("The file needs a list called “monitors”, like the files of the export.")]
    errors = [
        _("Unknown key “%(key)s” at the top of the file.") % {"key": key}
        for key in document
        if key not in ("version", "monitors")
    ]
    if document.get("version", VERSION) != VERSION:
        message = _("PulseWatch can only read files of version %(version)d.")
        errors.append(message % {"version": VERSION})
    if len(document["monitors"]) > MAX_MONITORS:
        errors.append(_("A file can hold at most %(count)d monitors.") % {"count": MAX_MONITORS})
    return document["monitors"], errors


def _entries(items: list[Any], user: User) -> Iterator[Entry]:
    names = [_name(item) for item in items]
    existing: dict[str, list[Monitor]] = defaultdict(list)
    for monitor in Monitor.objects.filter(name__in=[name for name in names if name]):
        existing[monitor.name].append(monitor)
    channels: dict[str, list[int]] = defaultdict(list)
    for pk, channel_name in NotificationChannel.objects.values_list("pk", "name"):
        channels[channel_name].append(pk)

    seen: set[str] = set()
    for number, (item, name) in enumerate(zip(items, names, strict=True), start=1):
        # Without a name, the form says what is wrong with it.
        entry = Entry(name or _("Monitor %(number)d") % {"number": number})
        if not isinstance(item, dict):
            entry.action = "error"
            entry.errors.append(_("This is not a list of settings."))
            yield entry
            continue
        values = dict(item)
        if name in seen:
            entry.errors.append(_("Another monitor in this file has the same name."))
        if name:
            seen.add(name)
        matches = existing.get(name, []) if name else []
        if len(matches) > 1:
            entry.errors.append(
                _(
                    "Several monitors have this name. Rename them, so that the import knows "
                    "which one to change."
                )
            )
        if "channels" in values:
            values["channels"] = _channel_ids(values["channels"], channels, entry.errors)

        entry.data = MonitorData(values, user=user, monitor=matches[0] if matches else None)
        if entry.data.is_valid():
            entry.changes = entry.data.changes
        else:
            entry.errors += [
                message if key == "__all__" else f"{key}: {message}"
                for key, messages in entry.data.errors.items()
                for message in messages
            ]
        if entry.errors:
            entry.action = "error"
        elif matches:
            entry.action = "change" if entry.changes else "keep"
        yield entry


def _name(item: Any) -> str | None:
    """The name of an entry, as the form would save it."""
    if isinstance(item, dict) and isinstance(item.get("name"), str):
        return item["name"].strip() or None
    return None


def _channel_ids(names: Any, channels: dict[str, list[int]], errors: list[str]) -> Any:
    """The IDs of the named channels. Problems go to `errors`."""
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        errors.append("channels: " + _("Enter a list of channel names."))
        return []
    ids = []
    for name in names:
        found = channels.get(name, [])
        if not found:
            errors.append(
                "channels: " + _("There is no channel called “%(name)s”.") % {"name": name}
            )
        elif len(found) > 1:
            errors.append(
                "channels: " + _("Several channels are called “%(name)s”.") % {"name": name}
            )
        else:
            ids.append(found[0])
    return ids
