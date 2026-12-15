"""API tokens: created on the account page, shown once, acting with the user's role.

Who may open which address is in test_roles.py.
"""

import logging
from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from pulsewatch.accounts import services, tokens
from pulsewatch.accounts.models import ApiToken

pytestmark = pytest.mark.django_db

ROOT = "/api/v1/"


def create(client, name="Grafana"):
    return client.post(reverse("account_token_create"), {"name": name})


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


# --- The account page --------------------------------------------------------------------


def test_a_new_token_is_shown_once(logged_in, user):
    response = create(logged_in)

    value = response.context["value"]
    page = response.content.decode()
    assert value.startswith("pw_")
    assert len(value) > 40
    assert value in page
    assert "curl -H" in page
    assert "no-store" in response.headers["Cache-Control"]
    token = ApiToken.objects.get()
    assert (token.user, token.name, token.last_used_at) == (user, "Grafana", None)
    assert value not in token.token_hash
    assert value not in logged_in.get(reverse("account")).content.decode()


def test_tokens_are_random(user):
    values = {tokens.create_token(user, "x")[1] for _ in range(20)}

    assert len(values) == 20


def test_the_account_page_lists_the_users_own_tokens(logged_in, user, make_user):
    tokens.create_token(user, "Grafana")
    tokens.create_token(make_user("bob", "editor"), "Bob's script")

    page = logged_in.get(reverse("account")).content.decode()

    assert "Grafana" in page
    assert "Not used yet" in page
    assert "Bob" not in page


def test_a_token_needs_a_name(logged_in):
    response = create(logged_in, name="")

    assert response.status_code == 200
    assert "This field is required." in response.content.decode()
    assert not ApiToken.objects.exists()


def test_viewers_can_have_tokens(client, make_user):
    client.force_login(make_user("bob", "viewer"))

    create(client)

    assert ApiToken.objects.get().user.username == "bob"


def test_delete_a_token(logged_in, user):
    token, value = tokens.create_token(user, "Grafana")

    response = logged_in.post(reverse("account_token_delete", args=[token.pk]))

    assert response.url == reverse("account")
    assert not ApiToken.objects.exists()
    assert Client().get(ROOT, headers=bearer(value)).status_code == 401


def test_nobody_can_delete_the_token_of_another_user(client, user, make_user):
    token, _value = tokens.create_token(user, "Grafana")
    client.force_login(make_user("ann", "admin"))

    response = client.post(reverse("account_token_delete", args=[token.pk]))

    assert response.status_code == 404
    assert ApiToken.objects.exists()


def test_no_tokens_with_a_temporary_password(client, make_user):
    client.force_login(make_user("bob", "editor", must_change_password=True))

    response = create(client)

    assert response.url == reverse("account")
    assert not ApiToken.objects.exists()
    assert "API tokens" not in client.get(reverse("account")).content.decode()


def test_the_token_is_never_logged(logged_in, caplog):
    with caplog.at_level(logging.DEBUG):
        value = create(logged_in).context["value"]

    assert "API token" in caplog.text
    assert value not in caplog.text


# --- Using a token -----------------------------------------------------------------------


def test_a_token_acts_as_its_user(client, user):
    _token, value = tokens.create_token(user, "Grafana")

    response = client.get(ROOT, headers=bearer(value))

    assert response.status_code == 200
    assert response.json()["user"] == {"username": "alice", "role": "editor"}


@pytest.mark.parametrize(
    "header",
    [
        None,
        "Bearer",
        "Bearer pw_wrong",
        "Bearer not-a-token",
        "Basic YWxpY2U6czNjcmV0LXBhc3M=",
        "Token {value}",
        "{value}",
    ],
)
def test_requests_without_a_valid_token_are_refused(client, user, header):
    _token, value = tokens.create_token(user, "Grafana")
    headers = {"Authorization": header.format(value=value)} if header else {}

    response = client.get(ROOT, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
    assert response.headers["WWW-Authenticate"] == 'Bearer realm="PulseWatch"'


def test_the_scheme_is_case_insensitive(client, user):
    _token, value = tokens.create_token(user, "Grafana")

    assert client.get(ROOT, headers={"Authorization": f"bearer  {value} "}).status_code == 200


def test_a_new_role_applies_at_once(client, user):
    _token, value = tokens.create_token(user, "Grafana")
    user.role = "viewer"
    user.save()

    response = client.post("/api/v1/monitors/", {}, "application/json", headers=bearer(value))

    assert response.status_code == 403
    assert response.json()["error"] == "forbidden"


def test_locking_a_user_deletes_the_tokens(client, user, make_user):
    _token, value = tokens.create_token(user, "Grafana")
    client.force_login(make_user("ann", "admin"))

    client.post(reverse("users:edit", args=[user.pk]), {"username": "alice", "role": "editor"})

    user.refresh_from_db()
    assert not user.is_active
    assert not ApiToken.objects.exists()
    assert Client().get(ROOT, headers=bearer(value)).status_code == 401


def test_tokens_of_a_locked_user_do_not_work(client, user):
    _token, value = tokens.create_token(user, "Grafana")
    user.is_active = False
    user.save()

    assert client.get(ROOT, headers=bearer(value)).status_code == 401


def test_deleting_a_user_deletes_the_tokens(user, make_user):
    tokens.create_token(user, "Grafana")

    services.delete_user(user, new_owner=make_user("ann", "admin"))

    assert not ApiToken.objects.exists()


def test_a_temporary_password_does_not_stop_the_tokens(client, user):
    """A forgotten password is no reason to break the user's programs."""
    _token, value = tokens.create_token(user, "Grafana")
    services.set_temporary_password(user)

    assert client.get(ROOT, headers=bearer(value)).status_code == 200


def test_last_use_is_written_at_most_once_a_minute(client, user):
    token, value = tokens.create_token(user, "Grafana")

    client.get(ROOT, headers=bearer(value))
    token.refresh_from_db()
    first = token.last_used_at
    assert first is not None

    ApiToken.objects.update(last_used_at=first - timedelta(seconds=30))
    client.get(ROOT, headers=bearer(value))
    token.refresh_from_db()
    assert token.last_used_at == first - timedelta(seconds=30)

    ApiToken.objects.update(last_used_at=first - timedelta(minutes=2))
    client.get(ROOT, headers=bearer(value))
    token.refresh_from_db()
    assert token.last_used_at > timezone.now() - timedelta(seconds=5)
