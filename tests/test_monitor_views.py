"""Monitor screens: CRUD, ownership, "Check now", pause/resume, history, i18n.

`run_check` is replaced by a fake: these tests never touch the network.
"""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from pulsewatch.checks.models import CheckResult
from pulsewatch.monitors import views
from pulsewatch.monitors.forms import parse_headers
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


@pytest.fixture
def other_user(django_user_model):
    return django_user_model.objects.create_user(username="mallory", password="x-pass-123")


@pytest.fixture
def monitor(user):
    return Monitor.objects.create(owner=user, name="Example", url="https://example.com/")


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def fake_check(monkeypatch):
    """Replace run_check with one that stores a canned result."""
    calls = []

    def fake(monitor):
        calls.append(monitor.pk)
        now = timezone.now()
        Monitor.objects.filter(pk=monitor.pk).update(last_checked_at=now)
        return CheckResult.objects.create(
            monitor=monitor, checked_at=now, ok=True, status_code=200, response_ms=42
        )

    monkeypatch.setattr(views, "run_check", fake)
    return calls


def form_data(**overrides):
    data = {
        "name": "My API",
        "type": "http",
        "url": "https://api.example.com/health",
        "method": "GET",
        "expected_status": "200",
        "keyword": "",
        "body": "",
        "interval_s": "60",
        "timeout_s": "10",
        "fail_threshold": "3",
        "recover_threshold": "1",
        "headers_text": "",
    }
    data.update(overrides)
    return data


# --- Access ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["monitors:detail", "monitors:edit", "monitors:delete", "monitors:check"]
)
def test_login_required(client, monitor, name):
    response = client.get(reverse(name, args=[monitor.pk]))

    assert response.status_code == 302
    assert response.url.startswith("/login/")


@pytest.mark.parametrize(
    ("name", "method"),
    [
        ("monitors:detail", "get"),
        ("monitors:edit", "get"),
        ("monitors:edit", "post"),
        ("monitors:delete", "get"),
        ("monitors:delete", "post"),
        ("monitors:check", "post"),
        ("monitors:toggle_pause", "post"),
    ],
)
def test_other_users_monitors_are_invisible(client, other_user, monitor, fake_check, name, method):
    client.force_login(other_user)

    response = getattr(client, method)(reverse(name, args=[monitor.pk]))

    assert response.status_code == 404
    assert Monitor.objects.filter(pk=monitor.pk, is_active=True).exists()
    assert fake_check == []


def test_list_shows_only_own_monitors(logged_in, monitor, other_user):
    Monitor.objects.create(owner=other_user, name="Not yours", url="https://example.org/")

    content = logged_in.get("/").content.decode()

    assert "Example" in content
    assert "Not yours" not in content


def test_state_changing_views_reject_get(logged_in, monitor, fake_check):
    assert logged_in.get(reverse("monitors:check", args=[monitor.pk])).status_code == 405
    assert logged_in.get(reverse("monitors:toggle_pause", args=[monitor.pk])).status_code == 405
    assert fake_check == []


# --- List ------------------------------------------------------------------------------


def test_empty_list_invites_to_add(logged_in):
    content = logged_in.get("/").content.decode()

    assert "No monitors yet." in content
    assert reverse("monitors:create") in content


def test_list_shows_latest_result(logged_in, monitor):
    now = timezone.now()
    CheckResult.objects.create(monitor=monitor, ok=True, checked_at=now - timedelta(minutes=5))
    CheckResult.objects.create(
        monitor=monitor,
        ok=False,
        error_type="timeout",
        error_detail="no complete response within 10s",
        checked_at=now,
    )

    content = logged_in.get("/").content.decode()

    assert "Timeout" in content
    assert "no complete response within 10s" in content  # tooltip


def test_list_query_count_does_not_grow_with_monitors(
    logged_in, user, django_assert_max_num_queries
):
    for i in range(10):
        m = Monitor.objects.create(owner=user, name=f"M{i}", url="https://example.com/")
        CheckResult.objects.create(monitor=m, ok=True)

    with django_assert_max_num_queries(8):
        logged_in.get("/")


# --- Create / edit ---------------------------------------------------------------------


def test_create_monitor(logged_in, user):
    response = logged_in.post(reverse("monitors:create"), form_data())

    monitor = Monitor.objects.get(name="My API")
    assert response.status_code == 302
    assert response.url == reverse("monitors:detail", args=[monitor.pk])
    assert monitor.owner == user
    assert monitor.headers == {}
    assert monitor.next_check_at is not None


def test_create_keyword_monitor_with_headers(logged_in):
    logged_in.post(
        reverse("monitors:create"),
        form_data(
            type="keyword",
            keyword="ok",
            headers_text="Authorization: Bearer abc:def\n\nX-Api-Key:  123 ",
        ),
    )

    monitor = Monitor.objects.get(name="My API")
    assert monitor.type == "keyword"
    assert monitor.headers == {"Authorization": "Bearer abc:def", "X-Api-Key": "123"}


def test_url_without_scheme_becomes_https(logged_in):
    logged_in.post(reverse("monitors:create"), form_data(url="example.com/health"))

    assert Monitor.objects.get(name="My API").url == "https://example.com/health"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"interval_s": "10"}, "interval_s"),
        ({"url": "ftp://example.com/"}, "url"),
        ({"url": ""}, "url"),
        ({"type": "keyword", "keyword": ""}, "keyword"),
        ({"type": "tcp"}, "type"),
        ({"timeout_s": "60", "interval_s": "60"}, "timeout_s"),
        ({"headers_text": "no colon here"}, "headers_text"),
        ({"headers_text": "Host: evil.example"}, "headers_text"),
        ({"headers_text": "Bad Name: x"}, "headers_text"),
    ],
)
def test_invalid_input_is_rejected(logged_in, overrides, field):
    response = logged_in.post(reverse("monitors:create"), form_data(**overrides))

    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert not Monitor.objects.exists()


def test_edit_keeps_headers_when_left_empty(logged_in, monitor):
    monitor.headers = {"Authorization": "Bearer keep-me"}
    monitor.save()

    page = logged_in.get(reverse("monitors:edit", args=[monitor.pk])).content.decode()
    logged_in.post(reverse("monitors:edit", args=[monitor.pk]), form_data(name="Renamed"))

    assert "Authorization" in page  # names are shown ...
    assert "keep-me" not in page  # ... values never are
    monitor.refresh_from_db()
    assert monitor.name == "Renamed"
    assert monitor.headers == {"Authorization": "Bearer keep-me"}


def test_edit_replaces_headers(logged_in, monitor):
    monitor.headers = {"Authorization": "old"}
    monitor.save()

    logged_in.post(reverse("monitors:edit", args=[monitor.pk]), form_data(headers_text="X-New: 1"))

    monitor.refresh_from_db()
    assert monitor.headers == {"X-New": "1"}


def test_edit_clears_headers(logged_in, monitor):
    monitor.headers = {"Authorization": "old"}
    monitor.save()

    logged_in.post(reverse("monitors:edit", args=[monitor.pk]), form_data(clear_headers="on"))

    monitor.refresh_from_db()
    assert monitor.headers == {}


def test_shorter_interval_pulls_next_check_forward(logged_in, monitor):
    monitor.interval_s = 3600
    monitor.next_check_at = timezone.now() + timedelta(minutes=50)
    monitor.save()

    logged_in.post(reverse("monitors:edit", args=[monitor.pk]), form_data(interval_s="60"))

    monitor.refresh_from_db()
    assert monitor.next_check_at <= timezone.now() + timedelta(seconds=61)


def test_parse_headers_limits():
    too_many = "\n".join(f"X-H{i}: v" for i in range(21))

    with pytest.raises(Exception, match="At most 20"):
        parse_headers(too_many)
    with pytest.raises(Exception, match="too long"):
        parse_headers("X-Big: " + "a" * 5000)


# --- Detail and history --------------------------------------------------------------


def test_detail_shows_history_and_stats(logged_in, monitor):
    now = timezone.now()
    CheckResult.objects.create(monitor=monitor, ok=True, response_ms=100, checked_at=now)
    CheckResult.objects.create(
        monitor=monitor, ok=False, error_type="status", status_code=503, checked_at=now
    )
    CheckResult.objects.create(  # older than 24 h: not in the stats
        monitor=monitor, ok=False, error_type="dns", checked_at=now - timedelta(days=2)
    )

    response = logged_in.get(reverse("monitors:detail", args=[monitor.pk]))

    stats = response.context["stats"]
    assert stats == {"total": 2, "uptime": 50.0, "avg_ms": 100}
    content = response.content.decode()
    assert "Unexpected status code" in content
    assert "DNS error" in content


def test_history_is_paginated_and_htmx_gets_a_fragment(logged_in, monitor):
    now = timezone.now()
    CheckResult.objects.bulk_create(
        CheckResult(monitor=monitor, ok=True, checked_at=now - timedelta(minutes=i))
        for i in range(30)
    )
    url = reverse("monitors:detail", args=[monitor.pk])

    full = logged_in.get(url)
    fragment = logged_in.get(f"{url}?page=2", headers={**HTMX, "HX-Target": "results-section"})

    assert len(full.context["page"].object_list) == 25
    assert "<html" in full.content.decode()
    assert len(fragment.context["page"].object_list) == 5
    assert "<html" not in fragment.content.decode()
    assert 'id="results-section"' in fragment.content.decode()


# --- Check now -------------------------------------------------------------------------


def test_check_now_without_js_redirects_to_detail(logged_in, monitor, fake_check):
    response = logged_in.post(reverse("monitors:check", args=[monitor.pk]))

    assert fake_check == [monitor.pk]
    assert response.status_code == 302
    assert response.url == reverse("monitors:detail", args=[monitor.pk])


def test_check_now_from_list_returns_the_row(logged_in, monitor, fake_check):
    response = logged_in.post(
        reverse("monitors:check", args=[monitor.pk]), {"from": "list"}, headers=HTMX
    )

    content = response.content.decode()
    assert content.strip().startswith(f'<tr id="monitor-{monitor.pk}"')
    assert "42 ms" in content


def test_check_now_from_detail_returns_results_section(logged_in, monitor, fake_check):
    response = logged_in.post(reverse("monitors:check", args=[monitor.pk]), headers=HTMX)

    content = response.content.decode()
    assert 'id="results-section"' in content
    assert "<html" not in content
    assert response.context["stats"]["total"] == 1


def test_check_now_has_a_cooldown(logged_in, monitor, fake_check):
    url = reverse("monitors:check", args=[monitor.pk])

    logged_in.post(url, headers=HTMX)
    logged_in.post(url, headers=HTMX)

    assert fake_check == [monitor.pk]


def test_check_now_redirects_only_to_local_urls(logged_in, monitor, fake_check):
    url = reverse("monitors:check", args=[monitor.pk])

    local = logged_in.post(url, {"next": "/"})
    Monitor.objects.filter(pk=monitor.pk).update(last_checked_at=None)
    evil = logged_in.post(url, {"next": "https://evil.example/"})

    assert local.url == "/"
    assert evil.url == reverse("monitors:detail", args=[monitor.pk])


def test_check_now_on_unsupported_type(logged_in, user):
    tcp = Monitor.objects.create(owner=user, name="TCP", type="tcp", host="example.com", port=22)

    response = logged_in.post(reverse("monitors:check", args=[tcp.pk]), follow=True)

    assert "cannot be checked yet" in response.content.decode()
    assert not CheckResult.objects.exists()


# --- Pause / delete --------------------------------------------------------------------


def test_pause_and_resume(logged_in, monitor):
    url = reverse("monitors:toggle_pause", args=[monitor.pk])

    logged_in.post(url)
    monitor.refresh_from_db()
    assert monitor.is_active is False
    assert monitor.state == Monitor.State.PAUSED

    logged_in.post(url)
    monitor.refresh_from_db()
    assert monitor.is_active is True
    assert monitor.state == Monitor.State.UNKNOWN
    assert monitor.next_check_at <= timezone.now()


def test_paused_monitor_is_marked_in_list(logged_in, monitor):
    logged_in.post(reverse("monitors:toggle_pause", args=[monitor.pk]))

    assert "badge-paused" in logged_in.get("/").content.decode()


def test_delete_needs_confirmation(logged_in, monitor):
    CheckResult.objects.create(monitor=monitor, ok=True)
    url = reverse("monitors:delete", args=[monitor.pk])

    confirm = logged_in.get(url)
    assert "1 check result" in confirm.content.decode()
    assert Monitor.objects.filter(pk=monitor.pk).exists()

    response = logged_in.post(url)
    assert response.url == "/"
    assert not Monitor.objects.filter(pk=monitor.pk).exists()
    assert not CheckResult.objects.exists()


# --- i18n --------------------------------------------------------------------------------


def test_screens_in_turkish(logged_in, user, monitor):
    user.language = "tr"
    user.save()
    CheckResult.objects.create(monitor=monitor, ok=False, error_type="timeout")

    listing = logged_in.get("/").content.decode()
    detail = logged_in.get(reverse("monitors:detail", args=[monitor.pk])).content.decode()
    form = logged_in.get(reverse("monitors:create")).content.decode()

    assert "Monitör ekle" in listing
    assert "Şimdi kontrol et" in listing
    assert "Zaman aşımı" in listing
    assert "Kontrol geçmişi" in detail
    assert "Özel başlıklar" in form


def test_pages_load_csp_friendly_htmx(logged_in, monitor):
    content = logged_in.get("/").content.decode()

    assert "vendor/htmx-2.0.11.min.js" in content
    assert '"includeIndicatorStyles": false' in content
    assert '"allowEval": false' in content
    assert "X-CSRFToken" in content
