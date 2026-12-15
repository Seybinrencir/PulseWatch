"""Shared fixtures.

Translations are compiled from `locale/**/django.po` with polib before the test session,
so tests do not need GNU gettext installed. CI and the Docker image still compile with
Django's `compilemessages` to catch broken .po files.
"""

import functools
from pathlib import Path

import httpx
import polib
import pytest
import respx
from django.core.cache import cache
from django.utils import translation

from pulsewatch.engine.netguard import guarded_request
from pulsewatch.notifications.channels import base as channels_base
from pulsewatch.notifications.models import NotificationChannel
from tests.engine.conftest import PUBLIC_IP, FakeResolver, respond

TELEGRAM_IP = "149.154.167.220"
BOT_TOKEN = "123456789:AAExampleExampleExampleExample"
DISCORD_IP = "162.159.135.232"
DISCORD_URL = "https://discord.com/api/webhooks/1234/Example-Discord_Token"
SLACK_IP = "3.68.175.98"
SLACK_URL = "https://hooks.slack.com/services/T000/B000/ExampleSlackToken"

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"


def pytest_sessionstart(session: pytest.Session) -> None:
    for po_path in LOCALE_DIR.glob("*/LC_MESSAGES/django.po"):
        polib.pofile(str(po_path)).save_as_mofile(str(po_path.with_suffix(".mo")))


@pytest.fixture(autouse=True)
def reset_process_state():
    """The active language and the cache (login failures) outlive a test otherwise."""
    yield
    translation.deactivate()
    cache.clear()


@pytest.fixture
def make_user(django_user_model):
    def _make(username, role, **kwargs):
        fields = {"password": f"{username}-s3cret-pass", **kwargs}
        return django_user_model.objects.create_user(username=username, role=role, **fields)

    return _make


@pytest.fixture
def user(make_user):
    """An editor: may do everything except managing users."""
    return make_user("alice", "editor", password="s3cret-pass")


@pytest.fixture
def notification_network(monkeypatch):
    """Send notification requests through netguard into a respx router, never the network.

    Routes are written against the resolved IP, see tests/engine/conftest.py.
    """
    resolver = FakeResolver()
    resolver.add("api.telegram.org", TELEGRAM_IP)
    resolver.add("discord.com", DISCORD_IP)
    resolver.add("hooks.slack.com", SLACK_IP)
    resolver.add("hooks.example.com", PUBLIC_IP)
    resolver.add("nas.lan", "192.168.1.20")
    router = respx.Router(assert_all_called=False)
    monkeypatch.setattr(
        channels_base,
        "guarded_request",
        functools.partial(
            guarded_request, resolver=resolver, transport=httpx.MockTransport(router.handler)
        ),
    )
    return router


@pytest.fixture
def telegram_api(notification_network):
    """The mocked sendMessage endpoint; answers 200 unless a test says otherwise."""
    url = f"https://{TELEGRAM_IP}/bot{BOT_TOKEN}/sendMessage"
    return notification_network.post(url).mock(side_effect=respond(200, '{"ok": true}'))


@pytest.fixture
def discord_api(notification_network):
    """The mocked webhook; answers with the created message, as it does for `wait=true`."""
    url = DISCORD_URL.replace("discord.com", DISCORD_IP) + "?wait=true"
    return notification_network.post(url).mock(side_effect=respond(200, '{"id": "1"}'))


@pytest.fixture
def slack_api(notification_network):
    url = SLACK_URL.replace("hooks.slack.com", SLACK_IP)
    return notification_network.post(url).mock(side_effect=respond(200, "ok"))


@pytest.fixture
def make_channel(user):
    configs = {
        "email": {"recipients": ["ops@example.com"]},
        "webhook": {"url": "https://hooks.example.com/in"},
        "telegram": {"bot_token": BOT_TOKEN, "chat_id": "-100123"},
        "discord": {"webhook_url": DISCORD_URL},
        "slack": {"webhook_url": SLACK_URL},
    }

    def _make(kind="telegram", *, monitors=(), **kwargs):
        fields = {"owner": user, "name": f"My {kind}", "config": configs[kind], **kwargs}
        channel = NotificationChannel.objects.create(kind=kind, **fields)
        channel.monitors.set(monitors)
        return channel

    return _make
