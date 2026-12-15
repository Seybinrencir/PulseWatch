"""Prometheus metrics at /metrics (AGENTS.md 5.12). Who may open it is in test_roles.py."""

from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from pulsewatch.accounts.tokens import create_token
from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import MaintenanceWindow, Monitor
from pulsewatch.notifications.models import NotificationDelivery

pytestmark = pytest.mark.django_db


@pytest.fixture
def scrape(client, make_user):
    headers = {"Authorization": f"Bearer {create_token(make_user('bob', 'viewer'), 'Prom')[1]}"}

    def _scrape():
        response = client.get("/metrics", headers=headers)
        assert response.status_code == 200
        assert response.headers["Content-Type"] == "text/plain; version=0.0.4; charset=utf-8"
        return response.content.decode()

    return _scrape


def samples(text):
    """{'name{labels}': 'value'} of every sample line."""
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    return dict(line.rsplit(" ", 1) for line in lines)


def test_without_monitors(scrape):
    text = scrape()

    assert samples(text) == {
        f'pulsewatch_info{{version="{settings.PULSEWATCH_VERSION}"}}': "1",
        'pulsewatch_notification_deliveries{status="pending"}': "0",
        'pulsewatch_notification_deliveries{status="sent"}': "0",
        'pulsewatch_notification_deliveries{status="failed"}': "0",
    }
    assert "# TYPE pulsewatch_monitor_up gauge" in text
    assert "# HELP pulsewatch_monitor_up 1 if the monitor is up" in text


def test_monitors(scrape, user):
    now = timezone.now()
    up = Monitor.objects.create(
        owner=user, name="Shop", url="https://shop.example.com/", state="up", last_checked_at=now
    )
    CheckResult.objects.create(
        monitor=up, ok=True, response_ms=10, checked_at=now - timedelta(minutes=1)
    )
    CheckResult.objects.create(monitor=up, ok=True, response_ms=250, checked_at=now)
    down = Monitor.objects.create(
        owner=user, name="Database", type="tcp", host="db.example.com", port=5432, state="down"
    )
    CheckResult.objects.create(monitor=down, ok=False, error_type="timeout", checked_at=now)
    expires = now + timedelta(days=30)
    cert = Monitor.objects.create(
        owner=user,
        name="Certificate",
        type="ssl",
        host="example.com",
        port=443,
        is_active=False,
        state="paused",
        cert_expires_at=expires,
    )

    found = samples(scrape())

    shop = f'id="{up.pk}",name="Shop",type="http"'
    database = f'id="{down.pk}",name="Database",type="tcp"'
    certificate = f'id="{cert.pk}",name="Certificate",type="ssl"'
    assert found[f"pulsewatch_monitor_up{{{shop}}}"] == "1"
    assert found[f"pulsewatch_monitor_up{{{database}}}"] == "0"
    assert f"pulsewatch_monitor_up{{{certificate}}}" not in found  # paused
    assert found[f'pulsewatch_monitor_state{{{certificate},state="paused"}}'] == "1"
    assert found[f'pulsewatch_monitor_state{{{certificate},state="up"}}'] == "0"
    assert found[f"pulsewatch_monitor_response_seconds{{{shop}}}"] == "0.25"
    assert f"pulsewatch_monitor_response_seconds{{{database}}}" not in found
    timestamp = float(found[f"pulsewatch_monitor_last_check_timestamp_seconds{{{shop}}}"])
    assert timestamp == pytest.approx(now.timestamp())
    expiry = float(found[f"pulsewatch_monitor_cert_expiry_timestamp_seconds{{{certificate}}}"])
    assert expiry == pytest.approx(expires.timestamp())


def test_no_addresses(scrape, user):
    """Labels carry names, never URLs or hosts: those can hold secrets."""
    Monitor.objects.create(owner=user, name="Shop", url="https://shop.example.com/?key=s3cret")
    Monitor.objects.create(owner=user, name="DB", type="tcp", host="db.internal.lan", port=5432)

    text = scrape()

    assert "s3cret" not in text
    assert "internal" not in text


def test_label_values_are_escaped(scrape, user):
    Monitor.objects.create(owner=user, name='A "quoted"\\name\nhere', url="https://example.com/")

    text = scrape()

    assert 'name="A \\"quoted\\"\\\\name\\nhere"' in text


def test_notification_deliveries(scrape, user, make_channel):
    monitor = Monitor.objects.create(owner=user, name="Shop", url="https://example.com/")
    channel = make_channel("email")
    now = timezone.now()
    incident = Incident.objects.create(
        monitor=monitor, started_at=now, detected_at=now, last_failure_at=now, cause="timeout"
    )
    NotificationDelivery.objects.create(
        channel=channel, incident=incident, event="down", status="sent"
    )
    NotificationDelivery.objects.create(
        channel=channel, incident=incident, event="up", status="failed"
    )

    found = samples(scrape())

    assert found['pulsewatch_notification_deliveries{status="sent"}'] == "1"
    assert found['pulsewatch_notification_deliveries{status="failed"}'] == "1"
    assert found['pulsewatch_notification_deliveries{status="pending"}'] == "0"


def test_metrics_need_a_token(client):
    assert client.get("/metrics").status_code == 401


def test_maintenance(scrape, user):
    shop = Monitor.objects.create(owner=user, name="Shop", url="https://shop.example.com/")
    mail = Monitor.objects.create(owner=user, name="Mail", url="https://mail.example.com/")
    now = timezone.now()
    window = MaintenanceWindow.objects.create(
        owner=user,
        title="Upgrade",
        starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(hours=1),
    )
    window.monitors.add(shop)

    found = samples(scrape())

    assert found[f'pulsewatch_monitor_maintenance{{id="{shop.pk}",name="Shop",type="http"}}'] == "1"
    assert found[f'pulsewatch_monitor_maintenance{{id="{mail.pk}",name="Mail",type="http"}}'] == "0"
