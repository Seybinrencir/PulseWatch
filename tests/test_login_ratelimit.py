"""Login rate limiting and the Content-Security-Policy header (AGENTS.md 5.6)."""

import re

import pytest
import time_machine
from django.core.cache import cache
from django.test import RequestFactory

from pulsewatch.accounts.ratelimit import client_address

pytestmark = pytest.mark.django_db

BLOCKED = "Too many failed login attempts."


def login(client, username="alice", password="wrong", path="/login/", **extra):
    return client.post(path, {"username": username, "password": password}, **extra)


def fail(client, times, **kwargs):
    for _ in range(times):
        login(client, **kwargs)


def logged_in(client):
    return "_auth_user_id" in client.session


def test_correct_password_is_refused_after_five_failures(client, user):
    fail(client, 4)
    assert BLOCKED not in login(client).content.decode()  # the 5th failure

    response = login(client, password="s3cret-pass")

    assert BLOCKED in response.content.decode()
    assert not logged_in(client)


def test_the_block_ends_by_itself(client, user, settings):
    with time_machine.travel("2026-12-12T12:00:00Z", tick=False) as clock:
        fail(client, 5)
        clock.shift(settings.LOGIN_FAILURE_WINDOW_S - 1)
        # Trying again while blocked must not prolong the block.
        assert BLOCKED in login(client, password="s3cret-pass").content.decode()
        clock.shift(2)
        login(client, password="s3cret-pass")

    assert logged_in(client)


def test_a_successful_login_resets_the_count(client, user):
    for _ in range(3):
        fail(client, 4)
        login(client, password="s3cret-pass")
        assert logged_in(client)
        client.post("/logout/")


def test_other_addresses_and_users_are_not_blocked(client, user, django_user_model):
    django_user_model.objects.create_user(username="bob", password="s3cret-pass")
    fail(client, 5)

    login(client, username="bob", password="s3cret-pass")
    assert logged_in(client)
    client.post("/logout/")
    login(client, password="s3cret-pass", REMOTE_ADDR="198.51.100.7")
    assert logged_in(client)


def test_spelling_variants_of_a_username_share_one_count(client, user):
    for username in ("alice", "ALICE", "Alice", " alice", "aLiCe"):
        login(client, username=username)

    assert BLOCKED in login(client, password="s3cret-pass").content.decode()


def test_trying_many_usernames_blocks_the_address(client, user, settings):
    settings.LOGIN_FAILURE_LIMIT_PER_ADDRESS = 6
    for number in range(6):
        login(client, username=f"guess{number}")

    assert BLOCKED in login(client, password="s3cret-pass").content.decode()


def test_the_admin_login_is_covered(client, admin_user):
    fail(client, 5, username="admin", path="/admin/login/")

    login(client, username="admin", password="password", path="/admin/login/")

    assert not logged_in(client)


def test_login_works_when_the_cache_is_down(client, user, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise ConnectionError("redis://:secret@redis:6379")

    for name in ("get_many", "add", "delete"):
        monkeypatch.setattr(cache, name, broken)

    fail(client, 6)
    login(client, password="s3cret-pass")

    assert logged_in(client)
    assert "Login rate limit unavailable (ConnectionError)" in caplog.text
    assert "secret" not in caplog.text


def test_message_in_turkish(client, user):
    turkish = {"HTTP_ACCEPT_LANGUAGE": "tr"}
    fail(client, 5, **turkish)

    assert "Çok fazla başarısız giriş denemesi" in login(client, **turkish).content.decode()


@pytest.mark.parametrize(
    ("proxies", "forwarded", "expected"),
    [
        (0, "203.0.113.9", "10.0.0.1"),  # no proxy configured: the header is ignored
        (1, "203.0.113.9", "203.0.113.9"),
        (1, "1.1.1.1, 203.0.113.9", "203.0.113.9"),  # the first entry is forged
        (2, "1.1.1.1, 203.0.113.9, 10.0.0.2", "203.0.113.9"),
        (2, "203.0.113.9", "10.0.0.1"),  # did not come through both proxies
        (1, "", "10.0.0.1"),
    ],
)
def test_client_address(settings, proxies, forwarded, expected):
    settings.TRUSTED_PROXY_COUNT = proxies
    request = RequestFactory().get(
        "/", REMOTE_ADDR="10.0.0.1", headers={"X-Forwarded-For": forwarded}
    )

    assert client_address(request) == expected


# --- Content-Security-Policy -------------------------------------------------------


@pytest.mark.parametrize("path", ["/login/", "/setup/", "/healthz", "/admin/login/", "/nothing"])
def test_every_response_has_a_strict_csp(client, path):
    policy = client.get(path).headers["Content-Security-Policy"]

    assert "default-src 'none'" in policy
    assert "script-src 'self'" in policy
    assert "unsafe" not in policy


def test_debug_error_pages_keep_their_styles(client, settings):
    settings.DEBUG = True

    assert "Content-Security-Policy" not in client.get("/no-such-page").headers
    assert "Content-Security-Policy" in client.get("/login/").headers


def test_templates_have_no_inline_styles_or_scripts(settings):
    """Browsers would ignore them because of the policy, and no other test would notice."""
    inline = re.compile(r"<style|\sstyle=|<script(?![^>]*\ssrc=)|\son[a-z]+=", re.IGNORECASE)
    comment = re.compile(r"{#.*?#}")
    # Emails are not under the policy; their styles have to be inline.
    pages = [
        path
        for path in (settings.BASE_DIR / "templates").rglob("*.html")
        if "email" not in path.parts
    ]

    found = {path.name: inline.findall(comment.sub("", path.read_text("utf-8"))) for path in pages}

    assert len(found) > 20
    assert {name: matches for name, matches in found.items() if matches} == {}
