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


def test_login_page_has_password_toggle(client):
    response = client.get("/login/")
    content = response.content.decode()

    assert 'data-password-toggle="id_password"' in content
    assert 'aria-controls="id_password"' in content
    assert "js/password-toggle.js" in content
    # Hidden until the script runs, so the form still works without JavaScript.
    assert 'class="password-toggle" hidden' in content


def test_password_toggle_is_translated(client):
    response = client.get("/login/", HTTP_ACCEPT_LANGUAGE="tr")
    content = response.content.decode()

    assert 'data-label-show="Göster"' in content
    assert 'data-label-hide="Gizle"' in content
    assert 'aria-label="Parolayı göster"' in content  # noqa: RUF001 (Turkish dotless i)


def test_user_can_log_in_and_see_dashboard(client, user):
    response = client.post("/login/", {"username": "alice", "password": "s3cret-pass"})
    assert response.status_code == 302

    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert b"Dashboard" in dashboard.content
