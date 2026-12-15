"""Roles: who may open which address, and what the pages offer to whom (AGENTS.md 5.11)."""

import re

import pytest
from django.db import transaction
from django.urls import NoReverseMatch, URLResolver, get_resolver, resolve, reverse

from pulsewatch.accounts.tokens import create_token
from pulsewatch.api import views as api_views
from pulsewatch.checks.models import CheckResult
from pulsewatch.monitors import views as monitor_views
from pulsewatch.monitors.models import MaintenanceWindow, Monitor
from pulsewatch.notifications import outbox
from pulsewatch.notifications.models import NotificationChannel
from pulsewatch.statuspages.models import StatusPage
from tests.openapi import check_answer

pytestmark = pytest.mark.django_db

ANYONE, VIEWER, EDITOR, ADMIN = range(4)
ROLES = [None, "viewer", "editor", "admin"]  # in the order of the levels above

# Every address and the least that somebody needs to be to open it.
ACCESS = {
    "healthz": ANYONE,
    "login": ANYONE,
    "logout": ANYONE,
    "set_language": ANYONE,
    "setup": ANYONE,  # closed as soon as there is a user, see test_first_run.py
    "status_page": ANYONE,
    "home": VIEWER,
    "account": VIEWER,
    "account_token_create": VIEWER,  # tokens of one's own, which act with one's role
    "account_token_delete": VIEWER,
    "monitors:detail": VIEWER,
    "monitors:export": VIEWER,
    "monitors:maintenance_list": VIEWER,
    "notifications:list": VIEWER,
    "statuspages:list": VIEWER,
    "setup_monitor": EDITOR,
    "setup_notifications": EDITOR,
    "monitors:create": EDITOR,
    "monitors:import": EDITOR,
    "monitors:edit": EDITOR,
    "monitors:delete": EDITOR,
    "monitors:check": EDITOR,
    "monitors:toggle_pause": EDITOR,
    "monitors:maintenance_create": EDITOR,
    "monitors:maintenance_edit": EDITOR,
    "monitors:maintenance_delete": EDITOR,
    "notifications:create": EDITOR,
    "notifications:edit": EDITOR,
    "notifications:delete": EDITOR,
    "notifications:test": EDITOR,
    "statuspages:create": EDITOR,
    "statuspages:edit": EDITOR,
    "statuspages:new_link": EDITOR,
    "statuspages:delete": EDITOR,
    "users:list": ADMIN,
    "users:create": ADMIN,
    "users:edit": ADMIN,
    "users:password": ADMIN,
    "users:delete": ADMIN,
}

# The API and /metrics take a token instead of a session (AGENTS.md 5.12), and the methods
# that each address answers. Reading is open to every role, everything else needs an editor.
API_ACCESS = {
    "metrics": ["GET"],
    "api:root": ["GET"],
    "api:openapi": ["GET"],
    "api:monitors": ["GET", "POST"],
    "api:monitor": ["GET", "PATCH", "DELETE"],
    "api:monitor_check": ["POST"],
    "api:monitor_results": ["GET"],
    "api:monitor_export": ["GET"],
    "api:monitor_import": ["POST"],
    "api:incidents": ["GET"],
    "api:channels": ["GET"],
    "api:maintenance_windows": ["GET", "POST"],
    "api:maintenance_window": ["GET", "PATCH", "DELETE"],
}


@pytest.fixture
def urls(make_user, make_channel, monkeypatch):
    """The address behind each name in ACCESS, with something in the database to open."""
    monkeypatch.setattr(monitor_views, "run_check", lambda monitor: None)
    monkeypatch.setattr(
        api_views, "run_check", lambda monitor: CheckResult.objects.create(monitor=monitor, ok=True)
    )
    monkeypatch.setattr(outbox, "send_test", lambda channel: None)
    owner = make_user("owner", "editor")
    monitor = Monitor.objects.create(owner=owner, name="Example", url="https://example.com/")
    channel = make_channel("email", owner=owner, monitors=[monitor])
    public = StatusPage.objects.create(owner=owner, title="Our services", slug="shop")
    private = StatusPage.objects.create(
        owner=owner, title="Internal services", slug="internal", is_public=False
    )
    window = MaintenanceWindow.objects.create(
        owner=owner,
        title="Upgrade",
        repeat="weekly",
        weekdays="sun",
        start_time="03:00",
        end_time="04:00",
    )
    window.monitors.add(monitor)
    arguments = {
        "monitors:maintenance_edit": [window.pk],
        "monitors:maintenance_delete": [window.pk],
        "api:maintenance_window": [window.pk],
        "status_page": [public.slug],
        "notifications:create": ["email"],
        "account_token_delete": [token_of(owner).pk],  # see with_own_token()
        "monitors": [monitor.pk],
        "api": [monitor.pk],
        "notifications": [channel.pk],
        "statuspages": [private.pk],
        "users": [owner.pk],
    }

    def url(name):
        try:
            return reverse(name)
        except NoReverseMatch:
            return reverse(name, args=arguments.get(name) or arguments[name.partition(":")[0]])

    return {name: url(name) for name in [*ACCESS, *API_ACCESS]}


def token_of(user):
    token, _value = create_token(user, "Grafana")
    return token


def with_own_token(urls, person):
    """Users can delete only their own tokens."""
    return {
        **urls,
        "account_token_delete": reverse("account_token_delete", args=[token_of(person).pk]),
    }


def outcome(response):
    if response.status_code == 403:
        return "refused"
    if response.status_code == 302 and response.url.startswith("/login/?next="):
        return "login"
    assert response.status_code in (200, 302, 405)  # 405: opens only with the other method
    return "open"


def test_the_table_has_every_address():
    def names(patterns, prefix=""):
        for pattern in patterns:
            if not isinstance(pattern, URLResolver):
                yield prefix + pattern.name
            elif pattern.namespace != "admin":  # Django's own
                yield from names(pattern.url_patterns, f"{pattern.namespace}:")

    assert sorted(names(get_resolver().url_patterns)) == sorted([*ACCESS, *API_ACCESS])


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("role", ROLES)
def test_who_may_open_what(client, urls, make_user, role, method):
    person = make_user("bob", role) if role else None
    if person:
        urls = with_own_token(urls, person)
    level = ROLES.index(role)
    refused = "refused" if role else "login"
    expected = {name: "open" if level >= least else refused for name, least in ACCESS.items()}

    found = {}
    for name in ACCESS:
        url = urls[name]
        with transaction.atomic():  # undone, so that the next address finds everything again
            if person:
                client.force_login(person)
            found[name] = outcome(getattr(client, method)(url))
            transaction.set_rollback(True)

    assert found == expected


def test_refused_requests_change_nothing(client, urls, make_user):
    client.force_login(make_user("bob", "viewer"))
    everything = [
        Monitor,
        NotificationChannel,
        StatusPage,
        MaintenanceWindow,
        type(make_user("eve", "viewer")),
    ]
    before = [list(model.objects.order_by("pk").values()) for model in everything]

    for name, least in ACCESS.items():
        if least > VIEWER:
            client.post(urls[name], {"name": "Changed", "username": "changed", "role": "admin"})

    assert [list(model.objects.order_by("pk").values()) for model in everything] == before


@pytest.mark.parametrize("role", ROLES)
def test_pages_offer_only_what_the_role_may_do(client, urls, make_user, role):
    level = ROLES.index(role)
    if role:
        person = make_user("bob", role)
        client.force_login(person)
        urls = with_own_token(urls, person)

    allowed = {name for name, least in ACCESS.items() if least <= level}
    offered = set()
    for name in allowed:
        page = client.get(urls[name]).content.decode()
        paths = re.findall(r'(?:href|action|hx-get|hx-post)="(/[^"?#]*)', page)
        offered |= {resolve(path).view_name for path in paths if not path.startswith("/static/")}

    if role:
        # Exactly that: no forbidden button, and none is missing.
        not_linked = {"healthz", "login", "setup", "setup_monitor", "setup_notifications"}
        assert offered == allowed - not_linked
    else:
        assert offered <= allowed | {"home"}  # the logo leads strangers to the login page


@pytest.mark.parametrize("role", ROLES)
def test_who_may_use_the_api(client, urls, make_user, role):
    headers = {}
    if role:
        _token, value = create_token(make_user("bob", role), "Grafana")
        headers["Authorization"] = f"Bearer {value}"

    expected, found = {}, {}
    for name, methods in API_ACCESS.items():
        for method in methods:
            key = f"{method} {name}"
            if role is None:
                expected[key] = 401
            elif method == "GET" or role in ("editor", "admin"):
                expected[key] = "open"
            else:
                expected[key] = 403
            with transaction.atomic():
                response = client.generic(
                    method, urls[name], "{}", content_type="application/json", headers=headers
                )
                transaction.set_rollback(True)
            assert response.status_code in (200, 201, 204, 400, 401, 403), key
            if name != "metrics":  # Prometheus text, not part of the API document
                check_answer(method, urls[name], response)
            code = response.status_code
            found[key] = code if code in (401, 403) else "open"

    assert found == expected


def test_the_api_does_not_take_a_session(client, urls, make_user):
    client.force_login(make_user("bob", "admin"))

    for name in API_ACCESS:
        assert client.get(urls[name]).status_code == 401, name


@pytest.mark.parametrize("role", ROLES)
def test_the_django_admin_is_for_administrators(client, make_user, role):
    if role:
        client.force_login(make_user("bob", role))

    response = client.get("/admin/")

    if role == "admin":
        assert response.status_code == 200
        assert "/admin/accounts/" not in response.content.decode()  # see users.py instead
    else:
        assert response.url.startswith("/admin/login/")


def test_refused_page(client, urls, make_user):
    viewer = make_user("bob", "viewer", language="tr")
    client.force_login(viewer)

    content = client.get(urls["monitors:edit"]).content.decode()

    assert "İzin yok" in content
    assert 'href="/"' in content


def test_viewers_are_not_told_to_press_missing_buttons(client, urls, make_user):
    client.force_login(make_user("bob", "viewer"))
    assert "Check now" not in client.get(urls["monitors:detail"]).content.decode()

    Monitor.objects.update(is_active=False, state="paused")
    paused = client.get(urls["monitors:detail"]).content.decode()
    assert "This monitor is paused and not checked." in paused
    assert "Check now" not in paused

    Monitor.objects.all().delete()
    empty = client.get("/").content.decode()
    assert "No monitors yet." in empty
    assert "Add" not in empty


# --- Open pages of people who may no longer use them -----------------------------------------


HTMX = {"HX-Request": "true"}


def test_an_open_page_reloads_when_the_session_has_ended(client):
    response = client.get("/", headers={**HTMX, "HX-Target": "dashboard"})

    assert response.headers["HX-Refresh"] == "true"
    assert response.status_code == 204  # a redirect would put the login page into the page


def test_an_open_page_reloads_when_the_role_has_changed(client, urls, make_user):
    person = make_user("bob", "editor")
    client.force_login(person)
    person.role = "viewer"
    person.save()

    response = client.post(urls["monitors:check"], {"from": "list"}, headers=HTMX)

    assert response.status_code == 403
    assert response.headers["HX-Refresh"] == "true"


def test_other_answers_do_not_reload_the_page(client, urls, make_user):
    client.force_login(make_user("bob", "viewer"))

    assert "HX-Refresh" not in client.get("/", headers=HTMX).headers
    assert "HX-Refresh" not in client.get(urls["monitors:edit"]).headers
