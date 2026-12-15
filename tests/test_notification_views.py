"""Notification channel screens: CRUD, secrets, test button, monitor links.

Who may open them is in test_roles.py.
"""

import pytest
from django.urls import reverse
from django.utils import timezone

from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.models import NotificationChannel, NotificationDelivery
from tests.conftest import BOT_TOKEN, DISCORD_URL, SLACK_URL
from tests.engine.conftest import respond
from tests.test_monitor_views import form_data as monitor_form_data

pytestmark = pytest.mark.django_db

LIST = "/notifications/"


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


def telegram_data(**overrides):
    data = {
        "name": "Ops chat",
        "language": "en",
        "is_active": "on",
        "bot_token": BOT_TOKEN,
        "chat_id": "-100123",
    }
    data.update(overrides)
    return data


# --- Shared by all users -------------------------------------------------------------


def test_editing_the_channel_of_another_user_does_not_take_it_over(
    client, user, make_channel, make_user
):
    channel = make_channel()
    client.force_login(make_user("bob", "editor"))

    client.post(reverse("notifications:edit", args=[channel.pk]), telegram_data(bot_token=""))

    channel.refresh_from_db()
    assert (channel.name, channel.owner) == ("Ops chat", user)
    assert channel.config["bot_token"] == BOT_TOKEN


def test_viewers_see_the_channels_but_not_where_they_lead(client, make_channel, make_user):
    make_channel("email", name="Mail")
    make_channel("telegram", name="Chat")
    make_channel("webhook", name="Hook")
    client.force_login(make_user("bob", "viewer"))

    content = client.get(LIST).content.decode()

    assert [name for name in ("Mail", "Chat", "Hook") if name not in content] == []
    targets = ["ops@", "-100123", BOT_TOKEN, "hooks.example", "/in"]
    assert [text for text in targets if text in content] == []


def test_unknown_kind_is_404(logged_in):
    assert logged_in.get(LIST + "new/pigeon/").status_code == 404


# --- Create and edit ---------------------------------------------------------------


@pytest.mark.parametrize("kind", NotificationChannel.Kind.values)
def test_forms_render_in_both_languages(logged_in, user, monitor, kind):
    for language, title in (("en", "Add channel"), ("tr", "Kanal ekle")):
        user.language = language
        user.save()
        assert title in logged_in.get(f"{LIST}new/{kind}/").content.decode()


def test_create_telegram_channel(logged_in, user, monitor):
    response = logged_in.post(LIST + "new/telegram/", telegram_data(monitors=[monitor.pk]))

    assert response.status_code == 302
    channel = NotificationChannel.objects.get()
    assert channel.owner == user
    assert channel.kind == "telegram"
    assert channel.config == {"bot_token": BOT_TOKEN, "chat_id": "-100123"}
    assert list(channel.monitors.all()) == [monitor]


@pytest.mark.parametrize(
    ("kind", "url"),
    [
        ("discord", DISCORD_URL),
        ("discord", DISCORD_URL.replace("discord.com", "discordapp.com")),
        ("discord", DISCORD_URL.replace("discord.com/api", "ptb.discord.com/api/v10")),
        ("slack", SLACK_URL),
        ("slack", SLACK_URL.replace("slack.com", "slack-gov.com")),
    ],
)
def test_create_discord_and_slack_channels(logged_in, kind, url):
    data = {"name": "Chat", "language": "en", "webhook_url": f" {url} "}

    logged_in.post(f"{LIST}new/{kind}/", data)

    channel = NotificationChannel.objects.get()
    assert channel.kind == kind
    assert channel.config == {"webhook_url": url}


def test_create_email_channel_cleans_recipients(logged_in):
    data = {
        "name": "Mail",
        "language": "tr",
        "recipients": "a@example.com, b@example.com\na@example.com",
    }

    logged_in.post(LIST + "new/email/", data)

    channel = NotificationChannel.objects.get()
    assert channel.config == {"recipients": ["a@example.com", "b@example.com"]}
    assert channel.language == "tr"
    assert channel.is_active is False


@pytest.mark.parametrize(
    ("kind", "data", "error"),
    [
        ("email", {"recipients": "nobody"}, "is not a valid email address"),
        ("email", {"recipients": " , "}, "Enter at least one email address."),
        ("webhook", {"url": "ftp://example.com/x"}, "Only http:// and https://"),
        ("telegram", {"bot_token": "nope", "chat_id": "1"}, "does not look like a bot token"),
        (
            "telegram",
            {"bot_token": f"{BOT_TOKEN}/../x", "chat_id": "1"},
            "does not look like a bot token",
        ),
        ("telegram", {"bot_token": BOT_TOKEN, "chat_id": "my chat"}, "Enter a numeric chat ID"),
        ("telegram", {"chat_id": "1"}, "This field is required."),
        ("discord", {}, "This field is required."),
        ("discord", {"webhook_url": SLACK_URL}, "Enter the whole webhook URL."),
        ("discord", {"webhook_url": f"{DISCORD_URL}/../../x"}, "Enter the whole webhook URL."),
        (
            "discord",
            {"webhook_url": DISCORD_URL.replace("discord.com", "discord.com.evil.example")},
            "Enter the whole webhook URL.",
        ),
        (
            "discord",
            {"webhook_url": DISCORD_URL.replace("https:", "http:")},
            "Enter the whole webhook URL.",
        ),
        ("slack", {"webhook_url": DISCORD_URL}, "Enter the whole webhook URL."),
        ("slack", {"webhook_url": f"{SLACK_URL}?x=1"}, "Enter the whole webhook URL."),
    ],
)
def test_invalid_input(logged_in, kind, data, error):
    response = logged_in.post(f"{LIST}new/{kind}/", {"name": "X", "language": "en", **data})

    assert response.status_code == 200
    assert error in response.content.decode()
    assert not NotificationChannel.objects.exists()


def test_saved_secrets_are_kept_and_never_shown(logged_in, make_channel):
    telegram = make_channel()
    webhook = make_channel(
        "webhook", config={"url": "https://hooks.example.com/in", "secret": "s3cret-value"}
    )

    page = logged_in.get(reverse("notifications:edit", args=[telegram.pk])).content.decode()
    assert BOT_TOKEN not in page
    assert "-100123" in page
    page = logged_in.get(reverse("notifications:edit", args=[webhook.pk])).content.decode()
    assert "s3cret-value" not in page

    logged_in.post(
        reverse("notifications:edit", args=[telegram.pk]),
        telegram_data(bot_token="", chat_id="42"),
    )
    logged_in.post(
        reverse("notifications:edit", args=[webhook.pk]),
        {"name": "Hook", "language": "en", "url": "https://hooks.example.com/new"},
    )
    telegram.refresh_from_db()
    webhook.refresh_from_db()
    assert telegram.config == {"bot_token": BOT_TOKEN, "chat_id": "42"}
    assert webhook.config == {"url": "https://hooks.example.com/new", "secret": "s3cret-value"}


@pytest.mark.parametrize(("kind", "url"), [("discord", DISCORD_URL), ("slack", SLACK_URL)])
def test_saved_chat_webhook_is_kept_and_never_shown(logged_in, make_channel, kind, url):
    channel = make_channel(kind)
    edit = reverse("notifications:edit", args=[channel.pk])
    data = {"name": "Renamed", "language": "en", "webhook_url": ""}

    token = url.rpartition("/")[2]
    assert token not in logged_in.get(edit).content.decode()
    wrong = logged_in.post(edit, {**data, "webhook_url": f"{url}/wrong"}).content.decode()
    assert "Enter the whole webhook URL." in wrong
    assert token not in wrong

    logged_in.post(edit, data)
    channel.refresh_from_db()
    assert (channel.name, channel.config) == ("Renamed", {"webhook_url": url})

    logged_in.post(edit, {**data, "webhook_url": f"{url}New"})
    channel.refresh_from_db()
    assert channel.config == {"webhook_url": f"{url}New"}


def test_webhook_secret_can_be_removed(logged_in, make_channel):
    config = {"url": "https://hooks.example.com/in", "secret": "s3cret-value"}
    channel = make_channel("webhook", config=config)
    data = {"name": "Hook", "language": "en", "url": config["url"], "clear_secret": "on"}

    logged_in.post(reverse("notifications:edit", args=[channel.pk]), data)

    channel.refresh_from_db()
    assert channel.config == {"url": config["url"]}


def test_a_new_channel_covers_the_monitors_of_all_users(logged_in, monitor, make_user):
    bob = make_user("bob", "editor")
    other = Monitor.objects.create(owner=bob, name="Of Bob", url="https://example.org/")

    form = logged_in.get(LIST + "new/telegram/").context["form"]
    logged_in.post(LIST + "new/telegram/", telegram_data(monitors=[other.pk]))

    assert list(form.initial["monitors"]) == [monitor, other]
    assert list(NotificationChannel.objects.get().monitors.all()) == [other]


def test_delete(logged_in, make_channel):
    channel = make_channel()
    url = reverse("notifications:delete", args=[channel.pk])

    assert channel.name in logged_in.get(url).content.decode()
    assert NotificationChannel.objects.exists()
    logged_in.post(url)

    assert not NotificationChannel.objects.exists()


# --- Test button -------------------------------------------------------------------


def test_send_test_notification(logged_in, make_channel, telegram_api):
    url = reverse("notifications:test", args=[make_channel().pk])

    assert logged_in.get(url).status_code == 405
    content = logged_in.post(url, headers={"HX-Request": "true"}).content.decode()

    assert telegram_api.call_count == 1
    assert "Test notification sent" in content
    assert "<html" not in content


def test_send_test_notification_shows_the_error(logged_in, make_channel, telegram_api):
    body = '{"ok": false, "description": "Unauthorized"}'
    telegram_api.mock(side_effect=respond(401, body))

    response = logged_in.post(reverse("notifications:test", args=[make_channel().pk]), follow=True)

    content = response.content.decode()
    assert "failed: Telegram answered with 401: Unauthorized" in content
    assert BOT_TOKEN not in content
    assert not NotificationDelivery.objects.exists()


# --- Lists and monitor form --------------------------------------------------------


def test_list_shows_channels_and_failures(logged_in, make_channel, monitor, user):
    now = timezone.now()
    incident = Incident.objects.create(
        monitor=monitor, started_at=now, detected_at=now, last_failure_at=now, cause="dns"
    )
    NotificationDelivery.objects.create(
        channel=make_channel(monitors=[monitor]),
        incident=incident,
        event="down",
        status="failed",
        last_error="Telegram answered with 401: Unauthorized",
    )

    content = logged_in.get(LIST).content.decode()
    assert "My telegram" in content
    assert "Telegram answered with 401: Unauthorized" in content

    user.language = "tr"
    user.save()
    assert "Bildirimler" in logged_in.get(LIST).content.decode()


def test_list_query_count_does_not_grow(logged_in, make_channel, django_assert_max_num_queries):
    for _ in range(5):
        make_channel()

    with django_assert_max_num_queries(5):
        logged_in.get(LIST)


def test_new_monitor_preselects_active_channels(logged_in, make_channel):
    active, off = make_channel(name="Active one"), make_channel(name="Off one", is_active=False)

    form = logged_in.get(reverse("monitors:create")).context["form"]

    assert list(form.initial["channels"]) == [active]
    assert "Off one · Telegram (off)" in str(form["channels"])
    assert off in form.fields["channels"].queryset


def test_monitor_form_saves_channels(logged_in, make_channel, monitor):
    channel = make_channel()

    logged_in.post(reverse("monitors:create"), monitor_form_data(channels=[channel.pk]))
    created = Monitor.objects.get(name="My API")
    assert list(created.channels.all()) == [channel]
    detail = logged_in.get(reverse("monitors:detail", args=[created.pk])).content.decode()
    assert channel.name in detail

    logged_in.post(reverse("monitors:edit", args=[created.pk]), monitor_form_data())
    assert not created.channels.exists()


def test_the_edit_form_preselects_only_the_channels_of_the_monitor(
    logged_in, monitor, make_channel
):
    linked = make_channel(name="Linked", monitors=[monitor])
    make_channel(name="Not linked")

    form = logged_in.get(reverse("monitors:edit", args=[monitor.pk])).context["form"]

    assert list(form.initial["channels"]) == [linked]


def test_a_monitor_can_use_the_channels_of_other_users(logged_in, make_channel, make_user):
    channel = make_channel(owner=make_user("bob", "editor"))

    logged_in.post(reverse("monitors:create"), monitor_form_data(channels=[channel.pk]))

    assert list(Monitor.objects.get().channels.all()) == [channel]
