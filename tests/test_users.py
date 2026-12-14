"""Managing users, temporary passwords and the user's own account (AGENTS.md 5.11)."""

import threading
from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import connection
from django.db.models import PROTECT
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from pulsewatch.accounts import services, users
from pulsewatch.accounts.models import User
from pulsewatch.checks.models import CheckResult
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.models import NotificationChannel
from pulsewatch.statuspages.models import StatusPage

pytestmark = pytest.mark.django_db

LIST = "/users/"
ACCOUNT = "/account/"
NEW_PASSWORD = "correct-horse-battery"


@pytest.fixture
def admin(make_user):
    return make_user("ann", "admin")


@pytest.fixture
def manager(admin):
    """A second browser, in which an administrator is logged in."""
    browser = Client()
    browser.force_login(admin)
    return browser


def log_in(username, password):
    """A new browser after a login with this password."""
    browser = Client()
    browser.post("/login/", {"username": username, "password": password})
    return browser


def is_logged_in(browser):
    return browser.get(ACCOUNT).status_code == 200


def add_user(manager, username="bob", role="viewer"):
    return manager.post(reverse("users:create"), {"username": username, "role": role})


def edit(manager, user, **overrides):
    data = {"username": user.username, "role": user.role, "is_active": "on", **overrides}
    data = {name: value for name, value in data.items() if value is not None}
    return manager.post(reverse("users:edit", args=[user.pk]), data)


def content_of(response):
    return response.content.decode()


# --- Roles -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "can_edit", "can_manage_users"),
    [("admin", True, True), ("editor", True, False), ("viewer", False, False)],
)
def test_what_a_role_may_do(make_user, role, can_edit, can_manage_users):
    user = make_user("bob", role)

    assert (user.can_edit, user.can_manage_users) == (can_edit, can_manage_users)
    assert (user.is_staff, user.is_superuser) == (role == "admin", role == "admin")


def test_a_user_without_a_role_is_a_viewer(django_user_model):
    assert django_user_model.objects.create_user("bob").role == "viewer"


@pytest.mark.parametrize("update_fields", [None, ["role"]])
def test_djangos_own_flags_follow_the_role(admin, update_fields):
    admin.role = "editor"
    admin.save(update_fields=update_fields)

    admin.refresh_from_db()
    assert (admin.role, admin.is_staff, admin.is_superuser) == ("editor", False, False)


def test_createsuperuser_creates_an_administrator(monkeypatch):
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", NEW_PASSWORD)

    call_command("createsuperuser", interactive=False, username="root", email="", verbosity=0)

    user = User.objects.get()
    assert (user.role, user.is_superuser, user.must_change_password) == ("admin", True, False)
    assert user.check_password(NEW_PASSWORD)


# --- List and new users ----------------------------------------------------------------------


def test_list(manager, admin, make_user):
    make_user("bob", "editor", is_active=False)
    make_user("cem", "viewer", must_change_password=True)

    content = content_of(manager.get(LIST))

    assert [content.count(text) for text in ("ann", "bob", "cem", "(you)")] == [2, 1, 1, 1]
    for text in ("Administrator", "Editor", "Viewer", "Active", "Locked", "Never"):
        assert text in content
    assert "Temporary password" in content
    assert reverse("users:delete", args=[admin.pk]) not in content


def test_add_a_user(manager):
    response = add_user(manager, role="editor")

    password = response.context["password"]
    assert password in content_of(response)
    assert "no-store" in response.headers["Cache-Control"]
    user = User.objects.get(username="bob")
    assert (user.role, user.is_active, user.must_change_password) == ("editor", True, True)
    assert user.check_password(password)
    assert password not in user.password
    assert "bob" in content_of(manager.get(LIST))


def test_temporary_passwords_are_random_and_easy_to_read(make_user):
    user = make_user("bob", "viewer")
    passwords = {services.set_temporary_password(user) for _ in range(20)}

    assert len(passwords) == 20
    for password in passwords:
        assert [len(part) for part in password.split("-")] == [4, 4, 4, 4]
        assert not set(password) & set("01ilo")


def test_a_new_user_gets_the_language_of_the_administrator(manager, admin):
    User.objects.filter(pk=admin.pk).update(language="tr")

    page = content_of(add_user(manager))

    assert "Geçici parola" in page
    assert User.objects.get(username="bob").language == "tr"


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"username": ""}, "username"),
        ({"username": "with space"}, "username"),
        ({"username": "ANN"}, "username"),  # the administrator is called ann
        ({"role": "owner"}, "role"),
        ({"role": ""}, "role"),
    ],
)
def test_invalid_input_is_rejected(manager, data, field):
    response = add_user(manager, **data)

    assert response.status_code == 200
    assert list(response.context["form"].errors) == [field]
    assert User.objects.count() == 1


# --- The first login -------------------------------------------------------------------------


def test_the_first_login_asks_for_a_new_password(manager):
    password = add_user(manager, role="admin").context["password"]
    bob = log_in("bob", password)

    for path in ("/", "/notifications/", LIST, "/admin/", "/setup/monitor/"):
        assert bob.get(path).url == ACCOUNT
    page = content_of(bob.get(ACCOUNT))
    assert "You have logged in with a temporary password." in page
    assert "old_password" not in page  # it was typed a moment ago
    assert 'href="/notifications/"' not in page  # no menu that leads back to this page

    response = bob.post(ACCOUNT, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})

    assert response.url == "/"
    assert "Your password has been changed." in content_of(bob.get("/"))
    user = User.objects.get(username="bob")
    assert user.check_password(NEW_PASSWORD)
    assert not user.must_change_password
    assert not is_logged_in(log_in("bob", password))


@pytest.mark.parametrize(
    ("first", "second", "field"),
    [
        ("{temporary}", "{temporary}", "new_password1"),
        (NEW_PASSWORD, "something-else", "new_password2"),
        ("short7!", "short7!", "new_password2"),
        ("password123", "password123", "new_password2"),
        ("", "", "new_password1"),
    ],
)
def test_the_new_password_has_to_be_a_good_one(manager, first, second, field):
    temporary = add_user(manager).context["password"]
    bob = log_in("bob", temporary)
    data = {"new_password1": first, "new_password2": second}

    response = bob.post(ACCOUNT, {k: v.format(temporary=temporary) for k, v in data.items()})

    assert field in response.context["form"].errors
    assert "You have logged in with a temporary password." in content_of(response)
    assert User.objects.get(username="bob").must_change_password


def test_language_and_logout_work_before_that(manager):
    bob = log_in("bob", add_user(manager).context["password"])

    bob.post("/i18n/setlang/", {"language": "tr", "next": ACCOUNT})
    assert "Geçici bir parolayla giriş yaptınız." in content_of(bob.get(ACCOUNT))

    bob.post("/logout/")
    assert bob.get(ACCOUNT).url.startswith("/login/")


def test_an_open_page_reloads_when_a_new_password_is_needed(manager):
    bob = log_in("bob", add_user(manager).context["password"])

    response = bob.get("/", headers={"HX-Request": "true", "HX-Target": "dashboard"})

    assert (response.status_code, response.headers["HX-Refresh"]) == (204, "true")


# --- Change a user ---------------------------------------------------------------------------


def test_a_new_role_counts_at_once(manager, make_user):
    bob = make_user("bob", "editor")
    browser = Client()
    browser.force_login(bob)
    assert browser.get("/monitors/new/").status_code == 200

    assert edit(manager, bob, username="robert", role="viewer").url == LIST

    bob.refresh_from_db()
    assert (bob.username, bob.role) == ("robert", "viewer")
    assert browser.get("/monitors/new/").status_code == 403
    assert "User “robert” saved." in content_of(manager.get(LIST))


def test_a_former_administrator_loses_the_django_admin(manager, make_user):
    bob = make_user("bob", "admin")
    browser = Client()
    browser.force_login(bob)
    assert browser.get("/admin/").status_code == 200

    edit(manager, bob, role="editor")

    assert browser.get("/admin/").status_code == 302
    assert browser.get(LIST).status_code == 403


def test_a_username_may_change_its_case_but_not_match_another(manager, make_user):
    bob = make_user("bob", "viewer")
    make_user("cem", "viewer")

    assert "username" in edit(manager, bob, username="Cem").context["form"].errors
    assert edit(manager, bob, username="Bob").status_code == 302


def test_locking_a_user_ends_the_open_sessions(manager, make_user):
    bob = make_user("bob", "editor", password=NEW_PASSWORD)
    make_user("cem", "editor", password=NEW_PASSWORD)
    browser, colleague = log_in("bob", NEW_PASSWORD), log_in("cem", NEW_PASSWORD)
    assert is_logged_in(browser)

    edit(manager, bob, is_active=None)

    assert not is_logged_in(browser)
    assert not is_logged_in(log_in("bob", NEW_PASSWORD))
    edit(manager, bob)  # unlocked again
    assert not is_logged_in(browser)
    assert is_logged_in(log_in("bob", NEW_PASSWORD))
    assert is_logged_in(colleague)


def test_a_forgotten_password(manager, make_user):
    bob = make_user("bob", "editor", password=NEW_PASSWORD)
    browser = log_in("bob", NEW_PASSWORD)
    url = reverse("users:password", args=[bob.pk])
    assert manager.get(url).status_code == 405

    response = manager.post(url)

    password = response.context["password"]
    assert password in content_of(response)
    assert "no-store" in response.headers["Cache-Control"]
    assert not is_logged_in(browser)
    assert not is_logged_in(log_in("bob", NEW_PASSWORD))
    assert log_in("bob", password).get("/").url == ACCOUNT


def test_passwords_never_get_into_the_log(manager, caplog):
    caplog.set_level("DEBUG")

    password = add_user(manager).context["password"]
    user = User.objects.get(username="bob")
    second = manager.post(reverse("users:password", args=[user.pk])).context["password"]

    assert f"User {user.pk} got a temporary password" in caplog.text
    assert password not in caplog.text
    assert second not in caplog.text


@pytest.mark.parametrize("name", ["edit", "password", "delete"])
def test_unknown_user(manager, name):
    assert manager.post(reverse(f"users:{name}", args=[9999])).status_code == 404


# --- Delete a user ---------------------------------------------------------------------------


def test_what_a_deleted_user_created_stays(manager, admin, make_user, make_channel):
    bob = make_user("bob", "editor")
    monitor = Monitor.objects.create(owner=bob, name="Example", url="https://example.com/")
    CheckResult.objects.create(monitor=monitor, ok=True)
    channel = make_channel(owner=bob, monitors=[monitor])
    page = StatusPage.objects.create(owner=bob, title="Our services", slug="shop")
    page.monitors.add(monitor)
    url = reverse("users:delete", args=[bob.pk])

    assert "Delete “bob”?" in content_of(manager.get(url))
    assert User.objects.filter(pk=bob.pk).exists()
    assert manager.post(url).url == LIST

    assert not User.objects.filter(pk=bob.pk).exists()
    for model in (Monitor, NotificationChannel, StatusPage):
        assert model.objects.get().owner == admin
    assert CheckResult.objects.count() == 1
    assert list(Monitor.objects.get().channels.all()) == [channel]
    assert list(StatusPage.objects.get().monitors.all()) == [monitor]


def test_a_deleted_user_is_logged_out(manager, make_user):
    bob = make_user("bob", "editor", password=NEW_PASSWORD)
    browser = log_in("bob", NEW_PASSWORD)

    manager.post(reverse("users:delete", args=[bob.pk]))

    assert not is_logged_in(browser)


def test_every_model_with_an_owner_is_handed_over():
    """A model that is missing in OWNED_MODELS would make its owner impossible to delete."""
    relations = [relation for relation in User._meta.related_objects]
    protected = {relation.related_model for relation in relations if relation.on_delete is PROTECT}

    assert protected == set(services.OWNED_MODELS)
    assert {r.related_model for r in relations if r.field.name == "owner"} == protected


# --- There is always an administrator --------------------------------------------------------


def test_administrators_cannot_lock_or_demote_themselves(manager, admin):
    page = content_of(manager.get(reverse("users:edit", args=[admin.pk])))
    assert "You cannot change your own role." in page
    assert "is_active" not in page
    assert "Forgotten password" not in page

    edit(manager, admin, username="anna", role="viewer", is_active=None)

    admin.refresh_from_db()
    assert (admin.username, admin.role, admin.is_active) == ("anna", "admin", True)


def test_administrators_cannot_delete_themselves(manager, admin, make_user):
    make_user("bob", "admin")
    url = reverse("users:delete", args=[admin.pk])

    assert manager.get(url).status_code == 403
    assert manager.post(url).status_code == 403

    assert User.objects.filter(pk=admin.pk).exists()


def test_administrators_change_their_own_password_on_their_account_page(manager, admin):
    old_hash = admin.password

    assert manager.post(reverse("users:password", args=[admin.pk])).url == ACCOUNT

    admin.refresh_from_db()
    assert admin.password == old_hash


@pytest.mark.parametrize("change", [{"role": "editor"}, {"is_active": False}, None])
def test_an_administrator_who_was_removed_meanwhile_is_refused(
    manager, admin, make_user, monkeypatch, change
):
    """Another request removes this administrator after the first look at the role."""
    bob = make_user("bob", "admin")
    lock = users._lock

    def slower(request, pk):
        rows = User.objects.filter(pk=admin.pk)
        rows.update(**change) if change else rows.delete()
        return lock(request, pk)

    monkeypatch.setattr(users, "_lock", slower)

    assert manager.post(reverse("users:delete", args=[bob.pk])).status_code == 403
    assert User.objects.filter(pk=bob.pk).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    not connection.features.has_select_for_update,
    reason="needs a database with row locks (PostgreSQL)",
)
def test_two_administrators_cannot_remove_each_other(admin, make_user, monkeypatch):
    other = make_user("bob", "admin")
    both_are_administrators = threading.Barrier(2, timeout=10)
    lock = users._lock
    statuses = []

    def lock_at_the_same_time(request, pk):
        both_are_administrators.wait()
        return lock(request, pk)

    monkeypatch.setattr(users, "_lock", lock_at_the_same_time)

    def demote(actor, target):
        browser = Client()
        browser.force_login(actor)
        try:
            statuses.append(edit(browser, target, role="viewer").status_code)
        finally:
            connection.close()

    threads = [
        threading.Thread(target=demote, args=pair) for pair in ((admin, other), (other, admin))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(statuses) == [302, 403]
    assert User.objects.filter(role="admin", is_active=True).count() == 1


# --- The user's own account ------------------------------------------------------------------


def change_password(browser, old, new=NEW_PASSWORD):
    data = {"old_password": old, "new_password1": new, "new_password2": new}
    return browser.post(ACCOUNT, data)


@pytest.mark.parametrize(
    ("role", "text"),
    [
        ("admin", "You can do everything, including managing users."),
        ("editor", "You can add, change and delete monitors"),
        ("viewer", "You can see everything, but change nothing."),
    ],
)
def test_the_account_page_explains_the_role(client, make_user, role, text):
    client.force_login(make_user("bob", role))

    content = content_of(client.get(ACCOUNT))

    assert text in content
    assert "temporary" not in content


def test_the_password_field_gets_the_focus_only_after_an_error(make_user):
    make_user("bob", "viewer", password="the-old-password")
    browser = log_in("bob", "the-old-password")

    assert "autofocus" not in content_of(browser.get(ACCOUNT))
    assert "autofocus" in content_of(change_password(browser, "wrong"))


def test_change_the_own_password(make_user):
    make_user("bob", "viewer", password="the-old-password")
    here, elsewhere = log_in("bob", "the-old-password"), log_in("bob", "the-old-password")

    response = change_password(here, "the-old-password")

    assert response.url == ACCOUNT
    assert "Your password has been changed." in content_of(here.get(ACCOUNT))
    assert not is_logged_in(elsewhere)
    assert is_logged_in(log_in("bob", NEW_PASSWORD))


def test_the_old_password_is_needed(make_user):
    user = make_user("bob", "viewer", password="the-old-password")
    browser = log_in("bob", "the-old-password")

    response = change_password(browser, "wrong")

    assert "old_password" in response.context["form"].errors
    user.refresh_from_db()
    assert user.check_password("the-old-password")


def test_changing_the_password_does_not_bring_back_an_old_role(make_user, monkeypatch):
    """An administrator changes the role while the password is being checked and hashed."""
    user = make_user("bob", "admin", password="the-old-password")
    browser = log_in("bob", "the-old-password")
    check_password = User.check_password

    def slower(self, raw_password):
        person = User.objects.get(pk=user.pk)
        person.role = "viewer"
        person.save()
        return check_password(self, raw_password)

    monkeypatch.setattr(User, "check_password", slower)

    assert change_password(browser, "the-old-password").status_code == 302

    user.refresh_from_db()
    assert (user.role, user.is_superuser) == ("viewer", False)


def test_choose_the_language(client, make_user):
    user = make_user("bob", "viewer")
    client.force_login(user)
    assert '<option value="en" selected>' in content_of(client.get(ACCOUNT))

    client.post("/i18n/setlang/", {"language": "tr", "next": ACCOUNT})

    user.refresh_from_db()
    assert user.language == "tr"
    content = content_of(client.get(ACCOUNT))
    assert '<option value="tr" selected>' in content
    assert "Hesabınız" in content


def test_expired_sessions_are_left_alone(make_user):
    """They are useless anyway, and there can be many."""
    user = make_user("bob", "viewer", password=NEW_PASSWORD)
    log_in("bob", NEW_PASSWORD)
    Session.objects.update(expire_date=timezone.now() - timedelta(days=1))

    services.end_sessions(user)

    assert Session.objects.count() == 1


def test_screens_in_turkish(manager, admin):
    User.objects.filter(pk=admin.pk).update(language="tr")

    assert "Kullanıcı ekle" in content_of(manager.get(LIST))
    form = content_of(manager.get(reverse("users:create")))
    assert "İzleyici" in form
    assert "Yöneticiler her şeyi yapabilir" in form
