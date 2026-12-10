import pytest

pytestmark = pytest.mark.django_db


def test_dashboard_requires_login(client):
    response = client.get("/")

    assert response.status_code == 302
    assert response.url.startswith("/login/")


def test_login_page_renders(client):
    response = client.get("/login/")

    assert response.status_code == 200
    assert b"Log in" in response.content


def test_user_can_log_in_and_see_dashboard(client, user):
    response = client.post("/login/", {"username": "alice", "password": "s3cret-pass"})
    assert response.status_code == 302

    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert b"Dashboard" in dashboard.content
