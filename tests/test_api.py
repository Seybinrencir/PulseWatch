"""The REST API (AGENTS.md 5.12). Tokens are in test_api_tokens.py, roles in test_roles.py.

`run_check` is replaced by a fake: these tests never touch the network. Every answer is
checked against openapi.yaml, see tests/openapi.py.
"""

import json
from datetime import UTC, datetime, time, timedelta

import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone

from pulsewatch.accounts.tokens import create_token
from pulsewatch.api import views
from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import MaintenanceWindow, Monitor
from tests.openapi import check_answer

pytestmark = pytest.mark.django_db

SECRET = "Bearer s3cret-api-key"


class Api:
    """A client that sends the token of a user and JSON, and checks the answers."""

    def __init__(self, user):
        self.client = Client(enforce_csrf_checks=True)  # the API does not need CSRF tokens
        self.headers = {"Authorization": f"Bearer {create_token(user, 'Tests')[1]}"}

    def request(self, method, path, data=None, **kwargs):
        body = json.dumps(data) if data is not None else ""
        kwargs.setdefault("content_type", "application/json")
        url = f"/api/v1/{path}"
        response = self.client.generic(method, url, body, headers=self.headers, **kwargs)
        check_answer(method, url, response)
        return response

    def get(self, path, **kwargs):
        url = f"/api/v1/{path}"
        response = self.client.get(url, headers=self.headers, **kwargs)
        check_answer("GET", url, response)
        return response

    def post(self, path, data=None, **kwargs):
        return self.request("POST", path, data, **kwargs)

    def patch(self, path, data=None, **kwargs):
        return self.request("PATCH", path, data, **kwargs)

    def delete(self, path):
        return self.request("DELETE", path)


@pytest.fixture
def api(user):
    return Api(user)


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


@pytest.fixture
def fake_check(monkeypatch):
    calls = []

    def fake(monitor):
        calls.append(monitor.pk)
        now = timezone.now()
        Monitor.objects.filter(pk=monitor.pk).update(last_checked_at=now)
        monitor.last_checked_at = now
        return CheckResult.objects.create(
            monitor=monitor, checked_at=now, ok=True, status_code=200, response_ms=42
        )

    monkeypatch.setattr(views, "run_check", fake)
    return calls


def test_root(api):
    body = api.get("").json()

    assert body == {
        "version": settings.PULSEWATCH_VERSION,
        "user": {"username": "alice", "role": "editor"},
    }


# --- Reading monitors ----------------------------------------------------------------------


def test_list_monitors(api, user, make_channel):
    http = Monitor.objects.create(
        owner=user,
        name="API",
        url="https://api.example.com/health",
        headers={"Authorization": SECRET},
    )
    tcp = Monitor.objects.create(
        owner=user, name="Database", type="tcp", host="db.example.com", port=5432
    )
    ssl = Monitor.objects.create(
        owner=user,
        name="Certificate",
        type="ssl",
        host="example.com",
        port=443,
        is_active=False,
        state="paused",
    )
    channel = make_channel("email", monitors=[http])

    response = api.get("monitors/")

    assert response.status_code == 200
    assert "no-cache" in response.headers["Cache-Control"]
    monitors = {item["name"]: item for item in response.json()["monitors"]}
    assert list(monitors) == ["API", "Certificate", "Database"]
    assert monitors["API"] == {
        "id": http.pk,
        "name": "API",
        "type": "http",
        "url": "https://api.example.com/health",
        "method": "GET",
        "expected_status": 200,
        "body": "",
        "interval_s": 60,
        "timeout_s": 10,
        "fail_threshold": 3,
        "recover_threshold": 1,
        "header_names": ["Authorization"],
        "channels": [channel.pk],
        "paused": False,
        "state": "unknown",
        "in_maintenance": False,
        "last_checked_at": None,
        "next_check_at": http.next_check_at.isoformat(),
        "created_at": http.created_at.isoformat(),
        "updated_at": http.updated_at.isoformat(),
    }
    assert {key: monitors["Database"][key] for key in ("type", "host", "port")} == {
        "type": "tcp",
        "host": "db.example.com",
        "port": 5432,
    }
    assert "url" not in monitors["Database"]
    assert "header_names" not in monitors["Database"]
    assert monitors["Certificate"]["cert_expiry_days"] == 14
    assert monitors["Certificate"]["cert_expires_at"] is None
    assert monitors["Certificate"]["paused"] is True
    assert monitors["Certificate"]["next_check_at"] is None
    assert ssl.pk == monitors["Certificate"]["id"]
    assert tcp.pk == monitors["Database"]["id"]
    assert "s3cret" not in response.content.decode()


def test_get_a_monitor(api, monitor):
    response = api.get(f"monitors/{monitor.pk}/")

    assert response.json()["name"] == "Example"


def test_unknown_monitor(api):
    response = api.get("monitors/999/")

    assert response.status_code == 404
    assert response.json() == {"error": "not_found", "detail": "Not found."}


# --- Adding monitors -----------------------------------------------------------------------


def test_add_a_monitor(api, user, make_channel):
    email = make_channel("email")
    make_channel("webhook", is_active=False)

    response = api.post("monitors/", {"name": "Shop", "url": "https://shop.example.com"})

    assert response.status_code == 201
    created = Monitor.objects.get(name="Shop")
    assert response.headers["Location"] == f"/api/v1/monitors/{created.pk}/"
    assert response.json()["id"] == created.pk
    assert (created.owner, created.url, created.interval_s) == (
        user,
        "https://shop.example.com",
        60,
    )
    assert created.next_check_at is not None
    # As on the page: a new monitor notifies every active channel.
    assert list(created.channels.all()) == [email]


def test_add_a_tcp_monitor_without_channels(api, make_channel):
    make_channel("email")

    response = api.post(
        "monitors/",
        {"name": "Database", "type": "tcp", "host": "db.example.com", "port": 5432, "channels": []},
    )

    assert response.status_code == 201
    created = Monitor.objects.get()
    assert (created.type, created.host, created.port) == ("tcp", "db.example.com", 5432)
    assert not created.channels.exists()


def test_add_a_dns_monitor(api):
    response = api.post(
        "monitors/",
        {
            "name": "Mail",
            "type": "dns",
            "host": "example.com",
            "record_type": "MX",
            "expected_answer": "mail.example.com",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert {key: body[key] for key in ("type", "host", "record_type", "dns_server")} == {
        "type": "dns",
        "host": "example.com",
        "record_type": "MX",
        "dns_server": "",
    }
    assert body["expected_answer"] == "mail.example.com"
    assert "port" not in body
    assert "url" not in body


def test_add_a_paused_monitor(api):
    api.post("monitors/", {"name": "Later", "url": "https://example.com", "paused": True})

    created = Monitor.objects.get()
    assert (created.is_active, created.state) == (False, "paused")


@pytest.mark.parametrize(
    ("data", "field", "message"),
    [
        ({"url": "https://example.com"}, "name", "This field is required."),
        ({"name": "x"}, "url", "A URL is required for HTTP monitors."),
        ({"name": "x", "url": "ftp://example.com"}, "url", "Only http:// and https:// URLs"),
        (
            {"name": "x", "url": "https://example.com", "interval_s": 10, "timeout_s": 5},
            "interval_s",
            "30",
        ),
        (
            {"name": "x", "url": "https://example.com", "interval_s": "60"},
            "interval_s",
            "whole number",
        ),
        ({"name": False, "url": "https://example.com"}, "name", "Enter text"),
        ({"name": "x", "url": "https://example.com", "channels": [999]}, "channels", "999"),
        ({"name": "x", "url": "https://example.com", "channels": [True]}, "channels", "IDs"),
        ({"name": "x", "url": "https://example.com", "paused": "yes"}, "paused", "true or false"),
        ({"name": "x", "url": "https://example.com", "type": "icmp"}, "type", "valid choice"),
        ({"name": "x", "url": "https://example.com", "interval": 60}, "interval", "Unknown"),
        ({"name": "x", "url": "https://example.com", "headers": ["Host: x"]}, "headers", "names"),
        (
            {"name": "x", "url": "https://example.com", "headers": {"Host": "example.org"}},
            "headers",
            "set by PulseWatch",
        ),
        (
            {"name": "x", "url": "https://example.com", "headers": {"X-A": "1\r\nX-B: 2"}},
            "headers",
            "one line",
        ),
        (
            {"name": "x", "url": "https://example.com", "headers": {"X-A": 1}},
            "headers",
            "names with text values",
        ),
    ],
)
def test_invalid_monitors_are_refused(api, data, field, message):
    response = api.post("monitors/", data)

    assert response.status_code == 400
    body = response.json()
    assert (body["error"], list(body["fields"])) == ("invalid", [field])
    assert message in " ".join(body["fields"][field])
    assert not Monitor.objects.exists()


def test_what_the_api_returns_can_be_sent_back(api, monitor):
    """Read-only keys such as `id` and `state` are ignored."""
    data = api.get(f"monitors/{monitor.pk}/").json()
    data["name"] = "Copy"

    response = api.post("monitors/", data)

    assert response.status_code == 201
    assert Monitor.objects.count() == 2


@pytest.mark.parametrize(
    ("body", "content_type", "status", "error"),
    [
        ("{", "application/json", 400, "invalid_json"),
        ("[1, 2]", "application/json", 400, "invalid_json"),
        ("[" * 100_000, "application/json", 400, "invalid_json"),
        (
            '{"name": "\udcff"}'.encode("utf-8", "surrogatepass"),
            "application/json",
            400,
            "invalid_json",
        ),
        ("name=x", "application/x-www-form-urlencoded", 415, "unsupported_media_type"),
    ],
)
def test_the_body_must_be_a_json_object(api, body, content_type, status, error):
    response = api.client.post(
        "/api/v1/monitors/", body, content_type=content_type, headers=api.headers
    )

    assert response.status_code == status
    assert response.json()["error"] == error


def test_messages_are_in_the_language_of_the_user(make_user):
    api = Api(make_user("bob", "editor", language="tr"))

    response = api.post("monitors/", {"url": "https://example.com"})

    assert response.json()["detail"] == "Bazı değerler geçerli değil; fields kısmına bakın."
    assert response.json()["fields"]["name"] == ["Bu alan zorunludur."]


# --- Changing and deleting -----------------------------------------------------------------


def test_change_a_monitor(api, monitor, make_channel):
    channel = make_channel("email", monitors=[monitor])

    response = api.patch(f"monitors/{monitor.pk}/", {"interval_s": 300})

    assert response.status_code == 200
    assert response.json()["interval_s"] == 300
    monitor.refresh_from_db()
    assert (monitor.name, monitor.interval_s) == ("Example", 300)
    assert list(monitor.channels.all()) == [channel]  # left out: kept


def test_change_the_type(api, monitor):
    response = api.patch(
        f"monitors/{monitor.pk}/", {"type": "tcp", "host": "example.com", "port": 22}
    )

    assert response.status_code == 200
    monitor.refresh_from_db()
    assert (monitor.type, monitor.target) == ("tcp", "example.com:22")


def test_editing_keeps_the_owner(make_user, monitor, user):
    Api(make_user("bob", "editor")).patch(f"monitors/{monitor.pk}/", {"name": "Renamed"})

    monitor.refresh_from_db()
    assert (monitor.name, monitor.owner) == ("Renamed", user)


def test_custom_headers(api, monitor):
    path = f"monitors/{monitor.pk}/"

    api.patch(path, {"headers": {"Authorization": SECRET, "X-Env": " prod "}})
    monitor.refresh_from_db()
    assert monitor.headers == {"Authorization": SECRET, "X-Env": "prod"}

    response = api.patch(path, {"name": "Renamed"})
    assert response.json()["header_names"] == ["Authorization", "X-Env"]
    assert "s3cret" not in response.content.decode()
    monitor.refresh_from_db()
    assert monitor.headers == {"Authorization": SECRET, "X-Env": "prod"}

    api.patch(path, {"headers": {}})
    monitor.refresh_from_db()
    assert monitor.headers == {}


def test_change_the_channels(api, monitor, make_channel):
    email, webhook = make_channel("email", monitors=[monitor]), make_channel("webhook")

    api.patch(f"monitors/{monitor.pk}/", {"channels": [webhook.pk]})

    assert list(monitor.channels.all()) == [webhook]
    assert email.monitors.count() == 0


def test_pause_and_resume(api, monitor):
    Incident.objects.create(
        monitor=monitor,
        started_at=timezone.now(),
        detected_at=timezone.now(),
        last_failure_at=timezone.now(),
        cause="timeout",
    )
    Monitor.objects.filter(pk=monitor.pk).update(state="down")

    paused = api.patch(f"monitors/{monitor.pk}/", {"paused": True}).json()

    assert (paused["paused"], paused["state"]) == (True, "paused")
    assert Incident.objects.get().resolved_at is not None

    resumed = api.patch(f"monitors/{monitor.pk}/", {"paused": False}).json()

    assert (resumed["paused"], resumed["state"]) == (False, "unknown")


def test_an_invalid_change_saves_nothing(api, monitor):
    response = api.patch(f"monitors/{monitor.pk}/", {"name": "Renamed", "timeout_s": 90})

    assert response.status_code == 400
    monitor.refresh_from_db()
    assert monitor.name == "Example"


def test_delete_a_monitor(api, monitor):
    response = api.delete(f"monitors/{monitor.pk}/")

    assert response.status_code == 204
    assert not Monitor.objects.exists()
    assert api.delete(f"monitors/{monitor.pk}/").status_code == 404


def test_methods_that_an_address_does_not_answer(api):
    response = api.request("PUT", "monitors/", {})

    assert response.status_code == 405
    assert response.json()["error"] == "method_not_allowed"
    assert response.headers["Allow"] == "GET, POST, HEAD, OPTIONS"


# --- Checks and results ------------------------------------------------------------------


def test_check_now(api, monitor, fake_check):
    response = api.post(f"monitors/{monitor.pk}/check/")

    assert response.status_code == 200
    body = response.json()
    assert fake_check == [monitor.pk]
    assert body["result"]["ok"] is True
    assert body["result"]["response_ms"] == 42
    assert body["monitor"]["last_checked_at"] is not None


def test_check_now_right_after_a_check_returns_that_result(api, monitor, fake_check):
    first = api.post(f"monitors/{monitor.pk}/check/").json()["result"]

    second = api.post(f"monitors/{monitor.pk}/check/").json()["result"]

    assert fake_check == [monitor.pk]
    assert second == first


def test_results(api, monitor):
    now = timezone.now()
    CheckResult.objects.bulk_create(
        CheckResult(monitor=monitor, checked_at=now - timedelta(minutes=number), ok=True)
        for number in range(150)
    )
    CheckResult.objects.create(
        monitor=monitor,
        checked_at=now + timedelta(seconds=1),
        ok=False,
        error_type="timeout",
        error_detail="no complete response within 10s",
    )
    path = f"monitors/{monitor.pk}/results/"

    first = api.get(path).json()

    assert first["count"] == 151
    assert len(first["results"]) == 100
    assert first["previous"] is None
    assert first["next"] == f"http://testserver/api/v1/{path}?page=2"
    assert first["results"][0]["error_type"] == "timeout"
    assert first["results"][0]["error_detail"] == "no complete response within 10s"
    assert first["results"][1]["error_type"] is None
    second = api.get(path, data={"page": 2}).json()
    assert len(second["results"]) == 51
    assert second["next"] is None
    assert api.get(path, data={"page": 3}).status_code == 404
    assert api.get(path, data={"page": "x"}).status_code == 404


def test_incidents(api, monitor, user):
    other = Monitor.objects.create(owner=user, name="Other", url="https://example.org/")
    now = timezone.now()

    def incident(monitor, hours_ago, resolved):
        started = now - timedelta(hours=hours_ago)
        return Incident.objects.create(
            monitor=monitor,
            started_at=started,
            detected_at=started,
            last_failure_at=started,
            resolved_at=started + timedelta(minutes=10) if resolved else None,
            cause="status",
            cause_detail="expected status 200, got 503",
        )

    closed = incident(monitor, 5, resolved=True)
    ongoing = incident(monitor, 1, resolved=False)
    elsewhere = incident(other, 3, resolved=True)

    def ids(**query):
        return [item["id"] for item in api.get("incidents/", data=query).json()["results"]]

    assert ids() == [ongoing.pk, elsewhere.pk, closed.pk]
    assert ids(monitor=monitor.pk) == [ongoing.pk, closed.pk]
    assert ids(open="true") == [ongoing.pk]
    assert ids(open="false", monitor=monitor.pk) == [closed.pk]
    first = api.get("incidents/").json()["results"][-1]
    assert first["monitor"] == {"id": monitor.pk, "name": "Example"}
    assert (first["cause"], first["duration_s"]) == ("status", 600)
    assert api.get("incidents/", data={"monitor": "x"}).status_code == 400
    assert api.get("incidents/", data={"open": "maybe"}).json()["error"] == "invalid_parameter"


def test_channels_without_their_configuration(api, monitor, make_channel):
    telegram = make_channel("telegram", monitors=[monitor], is_active=False)

    response = api.get("channels/")

    assert response.json() == {
        "channels": [
            {
                "id": telegram.pk,
                "name": "My telegram",
                "kind": "telegram",
                "language": "en",
                "active": False,
                "monitors": [monitor.pk],
            }
        ]
    }
    assert "AAExample" not in response.content.decode()


# --- YAML --------------------------------------------------------------------------------


def test_export_and_import(api, monitor):
    exported = api.get("monitors/export/")

    assert exported.headers["Content-Type"] == "application/yaml; charset=utf-8"
    text = exported.content.decode().replace("name: Example", "name: Copy")

    dry_run = api.client.post(
        "/api/v1/monitors/import/?dry_run=true",
        text,
        content_type="application/yaml",
        headers=api.headers,
    )

    assert dry_run.json() == {
        "ok": True,
        "applied": False,
        "errors": [],
        "monitors": [{"name": "Copy", "action": "add", "changes": [], "errors": []}],
    }
    assert Monitor.objects.count() == 1

    applied = api.client.post(
        "/api/v1/monitors/import/", text, content_type="application/yaml", headers=api.headers
    )

    assert applied.json()["applied"] is True
    assert Monitor.objects.filter(name="Copy").exists()


def test_an_import_with_errors_saves_nothing(api):
    text = "monitors:\n- name: Good\n  url: https://example.com\n- name: Bad\n"

    response = api.client.post(
        "/api/v1/monitors/import/", text, content_type="application/yaml", headers=api.headers
    )

    assert response.status_code == 400
    body = response.json()
    assert (body["ok"], body["applied"]) == (False, False)
    assert body["monitors"][1]["errors"] == ["url: A URL is required for HTTP monitors."]
    assert not Monitor.objects.exists()


# --- Maintenance windows ---------------------------------------------------------------------


def add_window(owner, *monitors, start=-1, end=1, **kwargs):
    """A window that happens once, from `start` until `end` hours from now."""
    now = timezone.now()
    fields = {
        "title": "Database upgrade",
        "starts_at": now + timedelta(hours=start),
        "ends_at": now + timedelta(hours=end),
        **kwargs,
    }
    window = MaintenanceWindow.objects.create(owner=owner, **fields)
    window.monitors.set(monitors)
    return window


def test_list_maintenance_windows(api, user, monitor):
    window = add_window(user, monitor)
    weekly = MaintenanceWindow.objects.create(
        owner=user,
        title="Backups",
        repeat="weekly",
        weekdays="thu,mon",
        start_time=time(23),
        end_time=time(1),
    )
    weekly.monitors.add(monitor)

    response = api.get("maintenance-windows/")

    assert response.status_code == 200
    backups, upgrade = response.json()["maintenance_windows"]
    assert upgrade == {
        "id": window.pk,
        "title": "Database upgrade",
        "repeat": "once",
        "starts_at": window.starts_at.isoformat(),
        "ends_at": window.ends_at.isoformat(),
        "monitors": [monitor.pk],
        "active": True,
        "next_period": {
            "starts_at": window.starts_at.isoformat(),
            "ends_at": window.ends_at.isoformat(),
        },
        "created_at": window.created_at.isoformat(),
        "updated_at": window.updated_at.isoformat(),
    }
    assert {key: backups[key] for key in ("weekdays", "start_time", "end_time", "time_zone")} == {
        "weekdays": ["mon", "thu"],
        "start_time": "23:00",
        "end_time": "01:00",
        "time_zone": settings.TIME_ZONE,
    }
    assert "starts_at" not in backups
    period = backups["next_period"]
    assert datetime.fromisoformat(period["ends_at"]) - datetime.fromisoformat(
        period["starts_at"]
    ) == timedelta(hours=2)


def test_monitors_say_whether_they_are_in_maintenance(api, user, monitor):
    add_window(user, monitor)

    assert api.get("monitors/").json()["monitors"][0]["in_maintenance"] is True
    assert api.get(f"monitors/{monitor.pk}/").json()["in_maintenance"] is True


def test_add_a_maintenance_window(api, user, monitor):
    body = {
        "title": "Database upgrade",
        "starts_at": "2030-01-05T02:00:00+01:00",
        "ends_at": "2030-01-05T04:00:00+01:00",
        "monitors": [monitor.pk],
    }

    response = api.post("maintenance-windows/", body)

    assert response.status_code == 201
    window = MaintenanceWindow.objects.get()
    assert response.headers["Location"] == f"/api/v1/maintenance-windows/{window.pk}/"
    assert window.owner == user
    assert window.repeat == "once"
    assert window.starts_at == datetime(2030, 1, 5, 1, tzinfo=UTC)
    data = response.json()
    assert data["active"] is False
    assert data["next_period"]["starts_at"] == "2030-01-05T01:00:00+00:00"


def test_add_a_weekly_maintenance_window(api, monitor):
    body = {
        "title": "Backups",
        "repeat": "weekly",
        "weekdays": ["sun"],
        "start_time": "03:00",
        "end_time": "04:00",
        "monitors": [monitor.pk],
    }

    response = api.post("maintenance-windows/", body)

    assert response.status_code == 201
    data = response.json()
    assert (data["weekdays"], data["start_time"], data["end_time"]) == (["sun"], "03:00", "04:00")


@pytest.mark.parametrize(
    ("data", "field", "message"),
    [
        ({"title": 5}, "title", "Enter text."),
        ({"starts_at": 1767225600}, "starts_at", "Enter text."),
        ({"starts_at": "soon"}, "starts_at", "Enter a valid date/time."),
        ({"monitors": "1"}, "monitors", "Enter a list of monitor IDs."),
        ({"monitors": [True]}, "monitors", "Enter a list of monitor IDs."),
        ({"monitors": []}, "monitors", "Choose at least one monitor."),
        (
            {"monitors": [999]},
            "monitors",
            "Select a valid choice. 999 is not one of the available choices.",
        ),
        ({"weekdays": "mon"}, "weekdays", 'Enter a list of days such as ["mon", "thu"].'),
        (
            {"repeat": "weekly", "weekdays": ["mon"], "start_time": "25:00", "end_time": "04:00"},
            "start_time",
            "Enter a valid time.",
        ),
        ({"colour": "blue"}, "colour", "Unknown setting."),
    ],
)
def test_invalid_maintenance_windows_are_refused(api, monitor, data, field, message):
    body = {
        "title": "Upgrade",
        "starts_at": "2030-01-05T02:00:00Z",
        "ends_at": "2030-01-05T04:00:00Z",
        "monitors": [monitor.pk],
        **data,
    }

    response = api.post("maintenance-windows/", body)

    assert response.status_code == 400
    error = response.json()
    assert error["error"] == "invalid"
    assert message in error["fields"][field]
    assert not MaintenanceWindow.objects.exists()


def test_change_a_maintenance_window(api, user, monitor):
    window = add_window(user, monitor)
    later = (window.ends_at + timedelta(hours=1)).isoformat()

    response = api.patch(f"maintenance-windows/{window.pk}/", {"title": "Longer", "ends_at": later})

    assert response.status_code == 200
    window.refresh_from_db()
    assert window.title == "Longer"
    assert window.ends_at.isoformat() == later
    assert list(window.monitors.all()) == [monitor]  # left out, so kept


def test_a_maintenance_window_can_be_sent_back_as_it_came(api, user, monitor):
    window = add_window(user, monitor)
    data = api.get(f"maintenance-windows/{window.pk}/").json()

    response = api.patch(f"maintenance-windows/{window.pk}/", data)

    assert response.status_code == 200
    assert response.json() == {**data, "updated_at": response.json()["updated_at"]}


def test_change_a_window_to_weekly(api, user, monitor):
    window = add_window(user, monitor)
    body = {"repeat": "weekly", "weekdays": ["sat"], "start_time": "22:00", "end_time": "23:00"}

    response = api.patch(f"maintenance-windows/{window.pk}/", body)

    assert response.status_code == 200
    assert "starts_at" not in response.json()
    window.refresh_from_db()
    assert window.starts_at is not None  # kept, but no longer used


def test_delete_a_maintenance_window(api, user, monitor):
    window = add_window(user, monitor)

    assert api.delete(f"maintenance-windows/{window.pk}/").status_code == 204

    assert not MaintenanceWindow.objects.exists()
    assert Monitor.objects.filter(pk=monitor.pk).exists()
    assert api.get(f"maintenance-windows/{window.pk}/").status_code == 404
