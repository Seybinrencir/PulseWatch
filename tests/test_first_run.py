"""First-run wizard: the administrator, a first monitor, a notification channel."""

import pytest
from django.urls import reverse

from pulsewatch.accounts import first_run
from pulsewatch.accounts.models import User
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery"


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


def create_account(client, **overrides):
    data = {"username": "admin", "password1": PASSWORD, "password2": PASSWORD, **overrides}
    return client.post("/setup/", data)


# --- Step 1: the administrator ---------------------------------------------------------------


def test_a_new_installation_leads_to_the_wizard(client):
    response = client.get("/", follow=True)

    assert response.redirect_chain[-1] == ("/setup/", 302)
    assert "Welcome to PulseWatch" in response.content.decode()
    assert "no-store" in response.headers["Cache-Control"]


def test_the_first_account_is_an_administrator(client):
    response = create_account(client)

    assert response.status_code == 302
    assert response.url == reverse("setup_monitor")
    user = User.objects.get()
    assert (user.username, user.is_staff, user.is_superuser) == ("admin", True, True)
    assert user.check_password(PASSWORD)
    assert client.get(response.url).status_code == 200  # logged in
    assert client.get("/admin/").status_code == 200


def test_the_account_gets_the_language_of_the_wizard(client):
    client.post("/i18n/setlang/", {"language": "tr", "next": "/setup/"})
    assert "PulseWatch'a hoş geldiniz" in client.get("/setup/").content.decode()

    create_account(client)

    assert User.objects.get().language == "tr"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"username": ""}, "username"),
        ({"password2": "something-else"}, "password2"),
        ({"password1": "short7!", "password2": "short7!"}, "password2"),
        ({"password1": "8462957103", "password2": "8462957103"}, "password2"),
        ({"password1": "password123", "password2": "password123"}, "password2"),
    ],
)
def test_invalid_accounts_are_rejected(client, overrides, field):
    response = create_account(client, **overrides)

    assert response.status_code == 200
    assert list(response.context["form"].errors) == [field]
    assert not User.objects.exists()


def test_the_wizard_is_closed_once_there_is_a_user(client, user):
    assert client.get("/setup/").url == "/"
    assert create_account(client).url == "/"

    assert list(User.objects.all()) == [user]
    assert client.get("/login/").status_code == 200


def test_two_requests_at_once_create_one_administrator(client, monkeypatch, django_user_model):
    """The other request creates its user after this one found none, but before the lock."""
    create = first_run._create_first_user

    def slower(form):
        django_user_model.objects.create_user(username="faster", password=PASSWORD)
        return create(form)

    monkeypatch.setattr(first_run, "_create_first_user", slower)

    assert create_account(client).url == "/"
    assert [user.username for user in User.objects.all()] == ["faster"]


# --- Steps 2 and 3 -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["setup_monitor", "setup_notifications"])
def test_later_steps_need_a_login(client, user, name):
    assert client.get(reverse(name)).url.startswith("/login/")


def test_first_monitor_needs_only_an_address(logged_in, user):
    response = logged_in.post("/setup/monitor/", {"url": "example.com/health", "name": ""})

    assert response.url == reverse("setup_notifications")
    monitor = Monitor.objects.get()
    assert (monitor.owner, monitor.name) == (user, "example.com")
    assert (monitor.type, monitor.url) == ("http", "https://example.com/health")
    assert monitor.is_active
    page = logged_in.get(response.url).content.decode()
    assert "Monitor “example.com” created." in page
    assert page.count('href="/notifications/new/') == 5


def test_first_monitor_with_a_name_notifies_existing_channels(logged_in, make_channel):
    active, _off = make_channel("email"), make_channel("webhook", is_active=False)

    logged_in.post("/setup/monitor/", {"url": "http://example.com/", "name": "My site"})

    monitor = Monitor.objects.get()
    assert monitor.name == "My site"
    assert list(monitor.channels.all()) == [active]


@pytest.mark.parametrize("url", ["", "ftp://example.com/", "no address"])
def test_invalid_first_monitor_is_rejected(logged_in, url):
    response = logged_in.post("/setup/monitor/", {"url": url, "name": ""})

    assert response.status_code == 200
    assert list(response.context["form"].errors) == ["url"]
    assert not Monitor.objects.exists()


def test_a_very_long_host_name_is_cut(logged_in):
    host = ".".join(["a" * 60] * 4)

    logged_in.post("/setup/monitor/", {"url": f"https://{host}/", "name": ""})

    assert Monitor.objects.get().name == host[:120]


def test_steps_can_be_skipped(logged_in):
    monitor_step = logged_in.get("/setup/monitor/").content.decode()
    channel_step = logged_in.get("/setup/notifications/").content.decode()

    assert 'href="/setup/notifications/"' in monitor_step
    assert 'class="btn" href="/"' in channel_step


def test_finished_steps_lead_on(logged_in, user, make_channel):
    monitor = Monitor.objects.create(owner=user, name="Example", url="https://example.com/")
    assert logged_in.get("/setup/monitor/").url == reverse("setup_notifications")

    make_channel(monitors=[monitor])
    assert logged_in.get("/setup/notifications/").url == "/"


def test_steps_in_turkish(logged_in, user):
    user.language = "tr"
    user.save()

    assert "Adım 2 / 3" in logged_in.get("/setup/monitor/").content.decode()
    assert "Bildirim alın" in logged_in.get("/setup/notifications/").content.decode()
