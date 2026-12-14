"""Status pages: who may see them, what they show, and the screens to manage them."""

from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from django.urls import reverse
from django.utils import timezone

from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.models import Monitor
from pulsewatch.statuspages.models import StatusPage

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}
URL = "/status/shop/"


@pytest.fixture
def other_user(django_user_model):
    return django_user_model.objects.create_user(username="mallory", password="x-pass-123")


@pytest.fixture
def make_monitor(user):
    def _make(name="Web shop", state="up", **kwargs):
        fields = {"owner": user, "url": "https://internal.example.com/health?key=abc", **kwargs}
        return Monitor.objects.create(name=name, state=state, **fields)

    return _make


@pytest.fixture
def make_page(user):
    def _make(*monitors, **kwargs):
        fields = {"owner": user, "title": "Our services", "slug": "shop", **kwargs}
        page = StatusPage.objects.create(**fields)
        page.monitors.set(monitors)
        return page

    return _make


@pytest.fixture
def manager(client, user):
    """A second browser, in which the owner is logged in."""
    browser = type(client)()
    browser.force_login(user)
    return browser


def add_incident(monitor, hours_ago, duration=None, **kwargs):
    started = timezone.now() - timedelta(hours=hours_ago)
    fields = {
        "started_at": started,
        "detected_at": started,
        "last_failure_at": started,
        "resolved_at": started + duration if duration else None,
        "cause": "timeout",
        "cause_detail": "timed out after 10 s",
    }
    return Incident.objects.create(monitor=monitor, **{**fields, **kwargs})


def save_page(manager, page=None, **overrides):
    data = {"title": "Our services", "slug": "shop", "is_public": "on", **overrides}
    data = {name: value for name, value in data.items() if value is not None}
    url = reverse("statuspages:edit", args=[page.pk]) if page else reverse("statuspages:create")
    return manager.post(url, data)


def token_of(response):
    """The token from the private link that the page shows once."""
    link, _, token = response.context["link"].partition("#")
    assert link == "http://testserver/status/shop/"
    assert len(token) >= 43
    return token


def content_of(response):
    return response.content.decode()


# --- Who may see a page --------------------------------------------------------------------


def test_a_public_page_needs_no_login(client, make_page, make_monitor):
    make_page(make_monitor())

    response = client.get(URL)

    assert response.status_code == 200
    assert "Our services" in content_of(response)
    assert "Web shop" in content_of(response)
    assert "no-store" in response.headers["Cache-Control"]
    assert not Session.objects.exists()


def test_a_private_page_tells_strangers_nothing(client, make_page, make_monitor, other_user):
    make_page(make_monitor(), is_public=False)

    anonymous = client.get(URL)
    client.force_login(other_user)
    logged_in = client.get(URL)

    for response in (anonymous, logged_in):
        assert response.status_code == 403
        assert "Private status page" in content_of(response)
        assert "Our services" not in content_of(response)
        assert "Web shop" not in content_of(response)


def test_the_owner_always_sees_the_page(manager, make_page):
    page = make_page(is_public=False)

    content = content_of(manager.get(URL))

    assert "Our services" in content
    assert reverse("statuspages:edit", args=[page.pk]) in content


def test_unknown_page(client):
    assert client.get(URL).status_code == 404


@pytest.mark.parametrize(
    "pasted", ["{token}", "  {token} ", "http://testserver/status/shop/#{token}"]
)
def test_the_private_link_opens_the_page(client, manager, pasted):
    token = token_of(save_page(manager, is_public=None))

    response = client.post(URL, {"token": pasted.format(token=token)})

    assert response.status_code == 302
    assert response.url == URL
    page = client.get(URL)
    assert page.status_code == 200
    assert "Our services" in content_of(page)
    assert "statuspages" not in content_of(page)  # no link to the management screens


@pytest.mark.parametrize("token", ["wrong", "x" * 43, "http://testserver/status/shop/"])
def test_a_wrong_token_is_refused(client, manager, token):
    save_page(manager, is_public=None)

    response = client.post(URL, {"token": token})

    assert response.status_code == 403
    assert "This link does not work." in content_of(response)
    assert "Our services" not in content_of(response)
    assert client.get(URL).status_code == 403


@pytest.mark.parametrize("token", ["", "x" * 43])
def test_a_private_page_without_a_token_stays_closed(client, make_page, token):
    make_page(is_public=False)  # for example switched to private in the Django admin
    session = client.session
    session["status-page-1"] = ""
    session.save()

    assert client.post(URL, {"token": token}).status_code == 403
    assert client.get(URL).status_code == 403


def test_only_the_hash_of_the_token_is_stored(manager):
    response = save_page(manager, is_public=None)
    token = token_of(response)

    assert "no-store" in response.headers["Cache-Control"]
    page = StatusPage.objects.get()
    assert len(page.access_token_hash) == 64
    stored = [str(value) for value in StatusPage.objects.values_list().get()]
    stored += [str(session.get_decoded()) for session in Session.objects.all()]
    assert not [value for value in stored if token in value]
    edit = content_of(manager.get(reverse("statuspages:edit", args=[page.pk])))
    assert token not in edit
    assert page.access_token_hash not in edit


def test_opening_a_page_changes_the_session_id(client, manager):
    token = token_of(save_page(manager, is_public=None))
    session = client.session
    session["planted"] = True
    session.save()

    client.post(URL, {"token": token})

    assert client.session.session_key != session.session_key


def test_a_new_link_locks_out_the_old_one(client, manager):
    old = token_of(save_page(manager, is_public=None))
    client.post(URL, {"token": old})
    page = StatusPage.objects.get()

    new = token_of(manager.post(reverse("statuspages:new_link", args=[page.pk])))

    assert new != old
    assert client.get(URL).status_code == 403
    assert client.post(URL, {"token": old}).status_code == 403
    assert client.post(URL, {"token": new}).status_code == 302


def test_an_open_page_reloads_when_its_access_ends(client, make_page):
    make_page(is_public=False)

    response = client.get(URL, headers=HTMX)

    assert response.status_code == 403
    assert response.headers["HX-Refresh"] == "true"


def test_public_again_ends_the_private_link(client, manager):
    old = token_of(save_page(manager, is_public=None))
    page = StatusPage.objects.get()

    assert save_page(manager, page).status_code == 302
    page.refresh_from_db()
    assert page.access_token_hash == ""
    assert client.get(URL).status_code == 200

    new = token_of(save_page(manager, page, is_public=None))
    assert new != old
    assert client.post(URL, {"token": old}).status_code == 403


def test_saving_a_private_page_keeps_its_link(client, manager):
    token = token_of(save_page(manager, is_public=None))

    response = save_page(manager, StatusPage.objects.get(), title="New title", is_public=None)

    assert response.status_code == 302  # no new link to show
    assert client.post(URL, {"token": token}).status_code == 302


# --- What a page shows ---------------------------------------------------------------------


def test_visitors_never_see_addresses_or_causes(client, make_page, make_monitor, user):
    web = make_monitor(state="down")
    tcp = make_monitor("Mail", type="tcp", url="", host="mail.internal.example.com", port=25)
    add_incident(web, hours_ago=1)
    add_incident(tcp, hours_ago=30, duration=timedelta(hours=2))
    CheckResult.objects.create(
        monitor=web, ok=False, error_type="timeout", error_detail="timed out after 10 s"
    )
    make_page(web, tcp)

    content = content_of(client.get(URL))

    assert "Ongoing" in content
    assert "2\xa0hours" in content
    secrets = ["internal.example.com", "key=abc", "Timeout", "timed out", user.username]
    assert [text for text in secrets if text in content] == []


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (["up", "up"], "All services are up"),
        (["up", "down"], "Some services are down"),
        (["unknown", "down"], "Some services are down"),
        (["down", "down"], "All services are down"),
        (["down", "paused"], "All services are down"),
        (["up", "paused"], "All services are up"),
        (["up", "unknown"], "All services are up"),
        (["unknown", "paused"], "No current data"),
        ([], "No current data"),
    ],
)
def test_overall_state(client, make_page, make_monitor, states, expected):
    make_page(*[make_monitor(f"Service {n}", state) for n, state in enumerate(states)])

    assert expected in content_of(client.get(URL))


def test_incidents_open_ones_first_and_only_recent_ones(client, make_page, make_monitor):
    shop, mail = make_monitor(), make_monitor("Mail", "down")
    add_incident(shop, hours_ago=24 * 100, duration=timedelta(hours=1))  # too old
    add_incident(shop, hours_ago=24 * 91, duration=timedelta(days=2))  # ended in time
    add_incident(shop, hours_ago=3, duration=timedelta(hours=1))
    add_incident(mail, hours_ago=50)
    add_incident(make_monitor("Not on the page"), hours_ago=1)
    make_page(shop, mail)

    incidents = client.get(URL).context["incidents"]

    assert [(i.monitor.name, i.is_open) for i in incidents] == [
        ("Mail", True),
        ("Web shop", False),
        ("Web shop", False),
    ]


def test_no_incidents(client, make_page, make_monitor):
    make_page(make_monitor())

    assert "No incidents in the last 90 days." in content_of(client.get(URL))


def test_a_page_without_monitors(client, make_page):
    make_page()

    assert "There are no services on this page yet." in content_of(client.get(URL))


def test_certificate_monitors_are_not_shown(client, manager, make_page, make_monitor):
    certificate = make_monitor("Certificate", "down", type="ssl", url="", host="example.com")
    make_page(make_monitor(), certificate)  # it was an HTTP monitor when it was added

    content = content_of(client.get(URL))

    assert "All services are up" in content
    assert "Certificate" not in content
    (row,) = manager.get(reverse("statuspages:list")).context["pages"]
    assert row.monitor_count == 1


def test_polling_gets_only_the_content(client, make_page, make_monitor):
    make_page(make_monitor())

    content = content_of(client.get(URL, headers=HTMX))

    assert content.count('id="status-page"') == 1
    assert "<html" not in content


def test_query_count_does_not_grow_with_monitors(
    client, make_page, make_monitor, django_assert_num_queries
):
    monitors = [make_monitor(f"Service {number}") for number in range(5)]
    for monitor in monitors:
        add_incident(monitor, hours_ago=1)
        CheckResult.objects.create(monitor=monitor, ok=True, response_ms=10)
    make_page(*monitors)

    with django_assert_num_queries(5):  # page, monitors, statistics, results, incidents
        client.get(URL)


def test_page_in_turkish(client, make_page, make_monitor):
    make_page(make_monitor(state="down"), make_monitor("Mail"))

    content = content_of(client.get(URL, headers={"accept-language": "tr"}))

    assert "Bazı hizmetler çalışmıyor" in content
    assert "Son 90 günde olay yok." in content


# --- Managing the pages ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["list", "create", "edit", "delete", "new_link"])
def test_management_needs_a_login(client, make_page, name):
    page = make_page()
    url = reverse(f"statuspages:{name}", args=[] if name in ("list", "create") else [page.pk])

    assert client.get(url).url.startswith("/login/")
    assert client.post(url).url.startswith("/login/")


@pytest.mark.parametrize("name", ["edit", "delete", "new_link"])
def test_other_users_pages_are_invisible(client, make_page, other_user, name):
    page = make_page()
    client.force_login(other_user)

    assert client.post(reverse(f"statuspages:{name}", args=[page.pk])).status_code == 404
    assert StatusPage.objects.get().access_token_hash == ""
    assert "Our services" not in content_of(client.get(reverse("statuspages:list")))


def test_create_a_public_page(manager, user, make_monitor):
    shop = make_monitor()
    make_monitor("Not chosen")

    response = save_page(manager, slug="Shop", monitors=[shop.pk])

    assert response.status_code == 302
    page = StatusPage.objects.get()
    assert (page.owner, page.title, page.slug, page.is_public) == (
        user,
        "Our services",
        "shop",
        True,
    )
    assert list(page.monitors.all()) == [shop]
    assert page.access_token_hash == ""
    listing = content_of(manager.get(reverse("statuspages:list")))
    assert "Status page “Our services” created." in listing
    assert 'href="/status/shop/"' in listing


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"title": ""}, "title"),
        ({"slug": ""}, "slug"),
        ({"slug": "our services"}, "slug"),
        ({"slug": "TAKEN"}, "slug"),
    ],
)
def test_invalid_input_is_rejected(manager, make_page, overrides, field):
    make_page(slug="taken")

    response = save_page(manager, **overrides)

    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert StatusPage.objects.count() == 1


def test_only_own_monitors_without_certificates_can_be_chosen(manager, make_monitor, other_user):
    foreign = make_monitor("Foreign", owner=other_user)
    certificate = make_monitor("Certificate", type="ssl", url="", host="example.com")

    form = content_of(manager.get(reverse("statuspages:create")))
    assert "http://testserver/status/" in form
    assert "Foreign" not in form
    assert "Certificate" not in form
    for monitor in (foreign, certificate):
        response = save_page(manager, monitors=[monitor.pk])
        assert "monitors" in response.context["form"].errors


def test_edit_a_page(manager, make_page, make_monitor):
    shop, mail = make_monitor(), make_monitor("Mail")
    page = make_page(shop)
    form = manager.get(reverse("statuspages:edit", args=[page.pk])).context["form"]
    assert list(form.initial["monitors"]) == [shop]

    response = save_page(manager, page, title="Status", slug="status", monitors=[mail.pk])

    assert response.status_code == 302
    page.refresh_from_db()
    assert (page.title, page.slug, list(page.monitors.all())) == ("Status", "status", [mail])


def test_a_rejected_change_does_not_offer_a_private_link(manager, make_page):
    page = make_page()

    response = save_page(manager, page, title="", is_public=None)

    assert "title" in response.context["form"].errors
    assert "Create a new link" not in content_of(response)
    page.refresh_from_db()
    assert page.is_public


def test_delete_needs_confirmation(manager, make_page, make_monitor):
    page = make_page(make_monitor())
    url = reverse("statuspages:delete", args=[page.pk])

    assert "Delete “Our services”?" in content_of(manager.get(url))
    assert StatusPage.objects.exists()
    assert manager.post(url).status_code == 302

    assert not StatusPage.objects.exists()
    assert Monitor.objects.count() == 1


def test_a_public_page_gets_no_private_link(manager, make_page):
    page = make_page()
    url = reverse("statuspages:new_link", args=[page.pk])

    assert manager.get(url).status_code == 405
    assert manager.post(url).status_code == 302

    page.refresh_from_db()
    assert page.access_token_hash == ""


def test_management_screens_in_turkish(manager, user):
    user.language = "tr"
    user.save()

    assert "Durum sayfası ekle" in content_of(manager.get(reverse("statuspages:list")))
    form = content_of(manager.get(reverse("statuspages:create")))
    assert "Bu sayfayı herkes görebilir" in form
    assert "Özel bağlantı" in content_of(save_page(manager, is_public=None))
