"""Monitors as YAML: export, the import plan and the import page (AGENTS.md 5.12).

The same import through the API is in test_api.py.
"""

import pytest
import yaml
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from pulsewatch.monitors import transfer
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db

EXPORT = "/monitors/export/"
IMPORT = "/monitors/import/"


def plan(text, user):
    return transfer.plan_import(text, user)


def entries(result):
    return [(entry.name, entry.action, entry.changes, entry.errors) for entry in result.entries]


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


# --- Export ------------------------------------------------------------------------------


def test_export(user, monitor, make_channel):
    Monitor.objects.filter(pk=monitor.pk).update(
        headers={"Authorization": "Bearer s3cret"}, body=""
    )
    Monitor.objects.create(
        owner=user,
        name="no",  # YAML would read a bare `no` as false
        type="keyword",
        url="https://example.com/status",
        method="POST",
        body='{"ping": true}',
        keyword="007",
        is_active=False,
        state="paused",
    )
    Monitor.objects.create(owner=user, name="Mail", type="tcp", host="mail.example.com", port=25)
    make_channel("email", monitors=[monitor])
    make_channel("telegram", monitors=[monitor])

    text = transfer.export_yaml()

    assert "s3cret" not in text
    assert "Authorization" not in text
    assert yaml.safe_load(text) == {
        "version": 1,
        "monitors": [
            {
                "name": "Example",
                "type": "http",
                "url": "https://example.com/",
                "method": "GET",
                "expected_status": 200,
                "interval_s": 60,
                "timeout_s": 10,
                "fail_threshold": 3,
                "recover_threshold": 1,
                "paused": False,
                "channels": ["My email", "My telegram"],
            },
            {
                "name": "Mail",
                "type": "tcp",
                "host": "mail.example.com",
                "port": 25,
                "interval_s": 60,
                "timeout_s": 10,
                "fail_threshold": 3,
                "recover_threshold": 1,
                "paused": False,
                "channels": [],
            },
            {
                "name": "no",
                "type": "keyword",
                "url": "https://example.com/status",
                "method": "POST",
                "expected_status": 200,
                "keyword": "007",
                "body": '{"ping": true}',
                "interval_s": 60,
                "timeout_s": 10,
                "fail_threshold": 3,
                "recover_threshold": 1,
                "paused": True,
                "channels": [],
            },
        ],
    }


def test_dns_monitors_in_the_export(user):
    Monitor.objects.create(owner=user, name="A", type="dns", host="example.com")
    Monitor.objects.create(
        owner=user,
        name="MX",
        type="dns",
        host="example.com",
        record_type="MX",
        dns_server="9.9.9.9",
        expected_answer="10 mail.example.com",
    )

    monitors = yaml.safe_load(transfer.export_yaml())["monitors"]

    settings = [
        {key: value for key, value in entry.items() if key not in ("interval_s", "timeout_s")}
        for entry in monitors
    ]
    assert [entry for entry in settings if entry["name"] == "A"] == [
        {
            "name": "A",
            "type": "dns",
            "host": "example.com",
            "record_type": "A",
            "fail_threshold": 3,
            "recover_threshold": 1,
            "paused": False,
            "channels": [],
        }
    ]
    mx = next(entry for entry in monitors if entry["name"] == "MX")
    assert (mx["dns_server"], mx["expected_answer"]) == ("9.9.9.9", "10 mail.example.com")


def test_an_export_imports_without_changes(user, monitor, make_channel):
    make_channel("email", monitors=[monitor])
    Monitor.objects.create(
        owner=user, name="Cert", type="ssl", host="example.com", port=443, is_active=False
    )
    Monitor.objects.create(
        owner=user,
        name="Records",
        type="dns",
        host="example.com",
        record_type="TXT",
        dns_server="9.9.9.9",
        expected_answer="v=spf1 -all",
    )

    result = plan(transfer.export_yaml(), user)

    assert result.ok
    assert entries(result) == [
        ("Cert", "keep", [], []),
        ("Example", "keep", [], []),
        ("Records", "keep", [], []),
    ]


def test_the_export_page(client, monitor, make_user):
    client.force_login(make_user("bob", "viewer"))

    response = client.get(EXPORT)

    assert response.headers["Content-Type"] == "application/yaml; charset=utf-8"
    assert response.headers["Content-Disposition"] == (
        'attachment; filename="pulsewatch-monitors.yaml"'
    )
    assert yaml.safe_load(response.content)["monitors"][0]["name"] == "Example"


def test_the_dashboard_offers_export_and_import(client, monitor, make_user):
    client.force_login(make_user("bob", "viewer"))
    page = client.get("/").content.decode()
    assert f'href="{EXPORT}"' in page
    assert f'href="{IMPORT}"' not in page

    client.force_login(make_user("eve", "editor"))
    page = client.get("/").content.decode()
    assert f'href="{IMPORT}"' in page

    Monitor.objects.all().delete()
    assert f'href="{EXPORT}"' not in client.get("/").content.decode()


# --- Import: what it does ------------------------------------------------------------------


def test_import_adds_changes_and_keeps(user, monitor, make_channel):
    email = make_channel("email")
    Monitor.objects.create(owner=user, name="Kept", url="https://kept.example.com/")
    Monitor.objects.create(owner=user, name="Not in the file", url="https://other.example.com/")
    text = """
version: 1
monitors:
- name: Example
  interval_s: 120
  channels: [My email]
- name: Kept
- name: New
  type: tcp
  host: db.example.com
  port: 5432
"""
    result = plan(text, user)

    assert result.ok
    assert entries(result) == [
        ("Example", "change", ["interval_s", "channels"], []),
        ("Kept", "keep", [], []),
        ("New", "add", [], []),
    ]
    assert Monitor.objects.get(name="Example").interval_s == 60  # nothing saved yet

    transfer.apply_import(result)

    monitor.refresh_from_db()
    assert (monitor.interval_s, monitor.url) == (120, "https://example.com/")
    assert list(monitor.channels.all()) == [email]
    new = Monitor.objects.get(name="New")
    assert (new.owner, new.target, new.interval_s) == (user, "db.example.com:5432", 60)
    assert list(new.channels.all()) == [email]  # a new monitor notifies every channel
    assert Monitor.objects.filter(name="Not in the file").exists()  # nothing is deleted


def test_import_pauses_and_resumes(user, monitor):
    Monitor.objects.create(
        owner=user, name="Paused", url="https://example.org/", is_active=False, state="paused"
    )
    text = """
monitors:
- {name: Example, paused: true}
- {name: Paused, paused: false}
- {name: New, url: "https://new.example.com", paused: true}
"""
    result = plan(text, user)

    assert [entry.changes for entry in result.entries] == [["paused"], ["paused"], []]
    transfer.apply_import(result)
    states = dict(Monitor.objects.values_list("name", "state"))
    assert states == {"Example": "paused", "Paused": "unknown", "New": "paused"}


def test_import_sets_custom_headers(user, monitor):
    text = """
monitors:
- name: Example
  headers:
    Authorization: Bearer s3cret
"""
    result = plan(text, user)

    assert entries(result) == [("Example", "change", ["headers"], [])]
    transfer.apply_import(result)
    monitor.refresh_from_db()
    assert monitor.headers == {"Authorization": "Bearer s3cret"}
    assert entries(plan(text, user)) == [("Example", "keep", [], [])]


def test_names_are_matched_without_surrounding_spaces(user, monitor):
    result = plan('monitors:\n- name: " Example "\n  interval_s: 90\n', user)

    assert entries(result) == [("Example", "change", ["interval_s"], [])]


def test_one_bad_entry_saves_nothing(user):
    result = plan(
        """
monitors:
- {name: Good, url: "https://example.com"}
- {name: Bad, url: "https://example.com", interval_s: 5, timeout_s: 1}
""",
        user,
    )

    assert not result.ok
    assert entries(result)[1] == (
        "Bad",
        "error",
        [],
        ["interval_s: Ensure this value is greater than or equal to 30."],
    )
    with pytest.raises(ValueError):
        transfer.apply_import(result)
    assert not Monitor.objects.exists()


# --- Import: problems ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("monitors: [\n", "This is not a valid YAML file. The first problem is in line 2."),
        ("- name: x\n", "The file needs a list called “monitors”, like the files of the export."),
        (
            "monitors: none\n",
            "The file needs a list called “monitors”, like the files of the export.",
        ),
        ("", "The file needs a list called “monitors”, like the files of the export."),
        ("monitors: []\nchannels: []\n", "Unknown key “channels” at the top of the file."),
        ("version: 2\nmonitors: []\n", "PulseWatch can only read files of version 1."),
        (
            "!!python/object:os.system {}\n",
            "This is not a valid YAML file. The first problem is in line 1.",
        ),
        ("monitors:\n" + "- {}\n" * 501, "A file can hold at most 500 monitors."),
    ],
)
def test_files_that_cannot_be_imported(user, text, error):
    result = plan(text, user)

    assert (result.ok, result.errors, result.entries) == (False, [error], [])


@pytest.mark.parametrize(
    "text",
    ['monitors:\n- name: "\\udcff"\n', "monitors: " + "[" * 10_000 + "]" * 10_000 + "\n"],
)
def test_files_with_what_no_database_stores(user, text):
    assert plan(text, user).errors == ["This is not a valid YAML file."]


def test_too_large_and_not_utf8(user):
    assert plan("#" * 1_000_001, user).errors == ["The file is larger than 1 MB."]
    assert plan("name: café".encode("latin-1"), user).errors == ["The file is not UTF-8 text."]
    assert plan("﻿monitors: []".encode(), user).ok  # a byte order mark is fine


@pytest.mark.parametrize(
    ("entry", "errors"),
    [
        ("- just text", ["This is not a list of settings."]),
        ("- {url: 'https://example.com'}", ["name: This field is required."]),
        (
            "- {name: no, url: 'https://example.com'}",
            ["name: Enter text (in quotes, if it looks like a number or yes/no)."],
        ),
        (
            "- {name: x, url: 'https://example.com', keyword: 007, type: keyword}",
            ["keyword: Enter text (in quotes, if it looks like a number or yes/no)."],
        ),
        ("- {name: x, url: 'https://example.com', colour: red}", ["colour: Unknown setting."]),
        (
            "- {name: x, url: 'https://example.com', channels: Ops}",
            ["channels: Enter a list of channel names."],
        ),
        (
            "- {name: x, url: 'https://example.com', channels: [Ops]}",
            ["channels: There is no channel called “Ops”."],
        ),
    ],
)
def test_entries_that_cannot_be_imported(user, entry, errors):
    result = plan(f"monitors:\n{entry}\n", user)

    assert not result.ok
    assert result.entries[0].action == "error"
    assert result.entries[0].errors == errors


def test_names_must_be_clear(user, make_channel):
    for _number in range(2):
        Monitor.objects.create(owner=user, name="Twin", url="https://example.com/")
        make_channel("email", name="Ops")
    text = """
monitors:
- {name: Twin}
- {name: New, url: "https://example.com", channels: [Ops]}
- {name: New, url: "https://example.com", channels: []}
"""
    result = plan(text, user)

    assert [entry.errors for entry in result.entries] == [
        [
            "Several monitors have this name. Rename them, so that the import knows "
            "which one to change."
        ],
        ["channels: Several channels are called “Ops”."],
        ["Another monitor in this file has the same name."],
    ]


# --- The import page -------------------------------------------------------------------------


def upload(client, text, name="monitors.yaml"):
    content = text.encode() if isinstance(text, str) else text
    return client.post(IMPORT, {"file": SimpleUploadedFile(name, content)})


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


def test_import_page(logged_in, monitor):
    text = "monitors:\n- {name: Example, interval_s: 120}\n- {name: New, url: 'https://new.example.com'}\n"

    preview = upload(logged_in, text)

    page = preview.content.decode()
    assert "What the import does" in page
    assert "interval_s" in page
    assert "Save 2 monitors" in page
    assert Monitor.objects.count() == 1
    content = preview.context["content"]
    assert content == text

    response = logged_in.post(IMPORT, {"content": content.replace("\n", "\r\n")})

    assert response.url == reverse("home")
    assert Monitor.objects.count() == 2
    assert Monitor.objects.get(name="Example").interval_s == 120
    page = logged_in.get(response.url).content.decode()
    assert "Import done: 1 added, 1 changed, 0 unchanged." in page


def test_import_page_with_errors(logged_in):
    page = upload(logged_in, "monitors:\n- {name: Bad}\n").content.decode()

    assert "The file has errors" in page
    assert "url: A URL is required for HTTP monitors." in page
    assert "Save" not in page


def test_import_page_with_nothing_to_change(logged_in, monitor):
    page = upload(logged_in, transfer.export_yaml()).content.decode()

    assert "There is nothing to save." in page


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ({}, "Choose a file."),
        (
            {"file": SimpleUploadedFile("big.yaml", b"#" * 1_000_001)},
            "The file is larger than 1 MB.",
        ),
        (
            {"file": SimpleUploadedFile("x.yaml", "é".encode("latin-1"))},
            "The file is not UTF-8 text.",
        ),
    ],
)
def test_import_page_refuses(logged_in, data, error):
    page = logged_in.post(IMPORT, data).content.decode()

    assert error in page


def test_a_changed_file_is_checked_again_before_it_is_saved(logged_in, monitor):
    response = logged_in.post(IMPORT, {"content": "monitors:\n- {name: Bad}\n"})

    assert response.status_code == 200
    assert not Monitor.objects.filter(name="Bad").exists()


def test_import_page_in_turkish(client, make_user):
    client.force_login(make_user("bob", "editor", language="tr"))

    page = upload(client, "monitors:\n- {name: Bad}\n").content.decode()

    assert "Monitörleri içe aktar" in page
    assert "url: HTTP monitörleri için URL gereklidir." in page
