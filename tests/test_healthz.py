import pytest
from django.db import DatabaseError

pytestmark = pytest.mark.django_db


def test_healthz_reports_ok(client):
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_healthz_returns_503_when_database_is_down(client, monkeypatch):
    def broken_cursor(*args, **kwargs):
        raise DatabaseError("connection refused")

    monkeypatch.setattr("pulsewatch.core.views.connection.cursor", broken_cursor)

    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json()["status"] == "error"


def test_healthz_rejects_post(client):
    assert client.post("/healthz").status_code == 405


def test_local_hosts_are_always_allowed():
    from config.settings.base import with_local_hosts

    assert with_local_hosts(["203.0.113.7"]) == ["203.0.113.7", "localhost", "127.0.0.1"]
    assert with_local_hosts(["127.0.0.1", "status.test"]) == [
        "127.0.0.1",
        "status.test",
        "localhost",
    ]
    assert with_local_hosts([]) == ["localhost", "127.0.0.1"]


def test_healthcheck_works_when_only_the_public_host_is_set(client, settings):
    from config.settings.base import with_local_hosts

    settings.ALLOWED_HOSTS = with_local_hosts(["203.0.113.7"])

    assert client.get("/healthz", HTTP_HOST="127.0.0.1").status_code == 200
    assert client.get("/healthz", HTTP_HOST="other.test").status_code == 400
