"""Monitor screens: CRUD, "Check now", pause/resume, history, i18n.

Who may open them is in test_roles.py.

`run_check` is replaced by a fake: these tests never touch the network.
"""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from pulsewatch.checks.models import CheckResult
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors import views
from pulsewatch.monitors.forms import parse_headers
from pulsewatch.monitors.models import Monitor

pytestmark = pytest.mark.django_db

HTMX = {"HX-Request": "true"}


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


# --- Shared by all users -------------------------------------------------------------


def test_everyone_sees_the_monitors_and_incidents_of_others(client, monitor, make_user):
    incident = open_incident(monitor)
    client.force_login(make_user("bob", "viewer"))

    response = client.get("/")

    assert response.context["monitors"] == [monitor]
    assert list(response.context["open_incidents"]) == [incident]
    assert client.get(reverse("monitors:detail", args=[monitor.pk])).status_code == 200


def test_editing_the_monitor_of_another_user_does_not_take_it_over(
    client, user, monitor, make_user
):
    client.force_login(make_user("bob", "editor"))

    client.post(reverse("monitors:edit", args=[monitor.pk]), form_data(name="Renamed"))

    monitor.refresh_from_db()
    assert (monitor.name, monitor.owner) == ("Renamed", user)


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
        ({"type": "tcp", "port": "22"}, "host"),
        ({"type": "tcp", "host": "example.com"}, "port"),
        ({"type": "tcp", "host": "example.com", "port": "70000"}, "port"),
        ({"type": "tcp", "host": "https://example.com", "port": "443"}, "host"),
        ({"type": "ssl", "host": "example.com", "cert_expiry_days": ""}, "cert_expiry_days"),
        ({"type": "ssl", "host": "example.com", "cert_expiry_days": "0"}, "cert_expiry_days"),
        ({"type": "icmp"}, "type"),
        ({"type": "dns", "host": ""}, "host"),
        ({"type": "dns", "host": "93.184.216.34"}, "host"),
        ({"type": "dns", "host": "example.com", "record_type": "SOA"}, "record_type"),
        ({"type": "dns", "host": "example.com", "dns_server": "dns.example"}, "dns_server"),
        (
            {"type": "dns", "host": "example.com", "expected_answer": "example.net"},
            "expected_answer",
        ),
        (
            {"type": "dns", "host": "example.com", "record_type": "MX", "expected_answer": "x y z"},
            "expected_answer",
        ),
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


def test_create_tcp_monitor(logged_in):
    response = logged_in.post(
        reverse("monitors:create"),
        form_data(type="tcp", url="", host="db.example.com", port="5432"),
    )

    monitor = Monitor.objects.get()
    assert response.url == reverse("monitors:detail", args=[monitor.pk])
    assert (monitor.type, monitor.host, monitor.port) == ("tcp", "db.example.com", 5432)


def test_create_ssl_monitor(logged_in):
    data = form_data(type="ssl", url="", host="example.com", port="", cert_expiry_days="21")

    logged_in.post(reverse("monitors:create"), data)

    monitor = Monitor.objects.get()
    assert (monitor.host, monitor.port, monitor.cert_expiry_days) == ("example.com", 443, 21)


def test_create_dns_monitor(logged_in):
    data = form_data(
        type="dns",
        url="",
        host="example.com",
        record_type="MX",
        dns_server=" 2606:4700:4700:0::1111 ",
        expected_answer="10 mail.example.com",
    )

    logged_in.post(reverse("monitors:create"), data)

    monitor = Monitor.objects.get()
    assert (monitor.type, monitor.host, monitor.record_type) == ("dns", "example.com", "MX")
    assert monitor.dns_server == "2606:4700:4700::1111"
    assert monitor.expected_answer == "10 mail.example.com"
    assert monitor.target == "example.com MX @2606:4700:4700::1111"


def test_dns_monitor_page(logged_in, user):
    monitor = Monitor.objects.create(
        owner=user, name="Mail", type="dns", host="example.com", record_type="MX"
    )

    page = logged_in.get(reverse("monitors:detail", args=[monitor.pk])).content.decode()

    assert ">example.com MX</p>" in page
    assert "System default" in page  # no DNS server of its own
    assert "Status code" not in page


def test_fields_of_other_types_are_ignored(logged_in):
    # Their inputs are hidden, so an error there could not be seen.
    data = form_data(
        type="tcp",
        host="example.com",
        port="22",
        url="ftp://not valid",
        expected_status="",
        keyword="left over",
        headers_text="no colon here",
        cert_expiry_days="-5",
        record_type="nonsense",
        dns_server="not an address",
        expected_answer="left over",
    )

    response = logged_in.post(reverse("monitors:create"), data)

    assert response.status_code == 302
    monitor = Monitor.objects.get()
    assert (monitor.url, monitor.keyword, monitor.headers) == ("", "", {})
    assert (monitor.expected_status, monitor.cert_expiry_days) == (200, 14)
    assert (monitor.record_type, monitor.dns_server, monitor.expected_answer) == ("A", "", "")


def test_switching_the_type_keeps_the_fields_of_the_old_one(logged_in, monitor):
    monitor.headers = {"Authorization": "Bearer keep-me"}
    monitor.save()
    url = reverse("monitors:edit", args=[monitor.pk])

    logged_in.post(url, form_data(type="tcp", url="", host="example.com", port="22"))

    monitor.refresh_from_db()
    assert monitor.target == "example.com:22"
    assert monitor.url == "https://example.com/"
    assert monitor.headers == {"Authorization": "Bearer keep-me"}


def test_a_new_target_forgets_the_old_certificate(logged_in, user):
    expires_at = timezone.now() + timedelta(days=60)
    monitor = Monitor.objects.create(
        owner=user, name="TLS", type="ssl", host="a.example", port=443, cert_expires_at=expires_at
    )
    url = reverse("monitors:edit", args=[monitor.pk])
    data = form_data(type="ssl", url="", host="a.example", port="443", cert_expiry_days="30")

    logged_in.post(url, data)
    monitor.refresh_from_db()
    assert monitor.cert_expires_at == expires_at

    logged_in.post(url, {**data, "host": "b.example"})
    monitor.refresh_from_db()
    assert monitor.cert_expires_at is None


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


@pytest.mark.parametrize(
    ("language", "expected", "expired"),
    [
        ("en", ["45 days", "expires in 45 days", "Warn before expiry"], "Expired"),
        ("tr", ["45 gün", "45 gün içinde doluyor", "Süre dolmadan önce uyar"], "Süresi doldu"),
    ],
)
def test_ssl_monitor_shows_the_expiry_date(logged_in, user, language, expected, expired):
    user.language = language
    user.save()
    monitor = Monitor.objects.create(
        owner=user,
        name="TLS",
        type="ssl",
        host="example.com",
        port=443,
        cert_expires_at=timezone.now() + timedelta(days=45, hours=1),
    )
    detail_url = reverse("monitors:detail", args=[monitor.pk])

    pages = logged_in.get("/").content.decode() + logged_in.get(detail_url).content.decode()

    assert "· example.com:443 ·" in pages  # in the list
    assert ">example.com:443</p>" in pages  # on its own page
    for text in expected:
        assert text in pages

    Monitor.objects.update(cert_expires_at=timezone.now() - timedelta(days=3))
    assert expired in logged_in.get(detail_url).content.decode()

    Monitor.objects.update(cert_expires_at=None)
    assert expired not in logged_in.get(detail_url).content.decode()


def test_http_details_are_only_shown_for_http_monitors(logged_in, user, monitor):
    tcp = Monitor.objects.create(owner=user, name="DB", type="tcp", host="example.com", port=5432)
    for m in (monitor, tcp):
        CheckResult.objects.create(monitor=m, ok=True, response_ms=12)

    http_page = logged_in.get(reverse("monitors:detail", args=[monitor.pk])).content.decode()
    tcp_page = logged_in.get(reverse("monitors:detail", args=[tcp.pk])).content.decode()

    assert "GET https://example.com/" in http_page
    assert ">example.com:5432</p>" in tcp_page
    for text in ("Expected status", "Custom headers", "Status code"):
        assert text in http_page
        assert text not in tcp_page


@pytest.mark.parametrize("path", ["home", "detail"])
def test_browsers_keep_pages_and_fragments_apart(logged_in, monitor, path):
    url = reverse("monitors:detail", args=[monitor.pk]) if path == "detail" else reverse("home")

    assert "HX-Request" in logged_in.get(url).headers["Vary"]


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


# --- Dashboard and incidents ---------------------------------------------------------


def open_incident(monitor, minutes_ago=5, **kwargs):
    started = timezone.now() - timedelta(minutes=minutes_ago)
    fields = {
        "started_at": started,
        "detected_at": started,
        "last_failure_at": started,
        "cause": "timeout",
        "cause_detail": "timed out after 10 s",
    }
    fields.update(kwargs)
    return Incident.objects.create(monitor=monitor, **fields)


def test_dashboard_counts_states(logged_in, user):
    for name, state in [("a", "up"), ("b", "up"), ("c", "down"), ("d", "paused")]:
        m = Monitor.objects.create(owner=user, name=name, url="https://example.com/")
        Monitor.objects.filter(pk=m.pk).update(state=state)
    Monitor.objects.create(owner=user, name="e", url="https://example.com/")

    response = logged_in.get(reverse("home"))

    assert response.context["counts"] == {"up": 2, "down": 1, "unknown": 1, "paused": 1}


def test_dashboard_shows_open_and_recent_incidents(logged_in, monitor):
    Monitor.objects.filter(pk=monitor.pk).update(state="down")
    current = open_incident(monitor)
    past = open_incident(monitor, minutes_ago=90, resolved_at=timezone.now() - timedelta(hours=1))

    response = logged_in.get(reverse("home"))

    assert list(response.context["open_incidents"]) == [current]
    assert list(response.context["recent_incidents"]) == [past]
    content = response.content.decode()
    assert "Open incidents" in content
    assert "Recent incidents" in content
    assert "(ongoing)" in content


def test_dashboard_without_incidents_hides_the_sections(logged_in, monitor):
    content = logged_in.get(reverse("home")).content.decode()

    assert "Open incidents" not in content
    assert "Recent incidents" not in content


def test_dashboard_polls_and_htmx_gets_a_fragment(logged_in, monitor):
    page = logged_in.get(reverse("home")).content.decode()
    assert 'hx-trigger="every 30s"' in page

    fragment = logged_in.get(reverse("home"), headers={**HTMX, "HX-Target": "dashboard"})

    assert fragment.status_code == 200
    content = fragment.content.decode()
    assert "<html" not in content
    assert 'id="dashboard"' in content


def test_dashboard_query_count_does_not_grow_with_incidents(
    logged_in, user, django_assert_max_num_queries
):
    for i in range(5):
        m = Monitor.objects.create(owner=user, name=f"m{i}", url="https://example.com/")
        open_incident(m)
        open_incident(m, minutes_ago=60, resolved_at=timezone.now() - timedelta(minutes=30))

    with django_assert_max_num_queries(10):
        logged_in.get(reverse("home"))


def test_row_shows_monitor_state(logged_in, monitor):
    Monitor.objects.filter(pk=monitor.pk).update(state="down")

    content = logged_in.get(reverse("home")).content.decode()

    assert '<span class="badge badge-down">Down</span>' in content


def test_detail_shows_state_and_incidents(logged_in, monitor):
    Monitor.objects.filter(pk=monitor.pk).update(state="down")
    open_incident(monitor)

    content = logged_in.get(reverse("monitors:detail", args=[monitor.pk])).content.decode()

    assert '<span class="badge badge-down">Down</span>' in content
    assert "Incidents" in content
    assert "Ongoing" in content
    assert "timed out after 10 s" in content


def test_edit_does_not_overwrite_state_written_by_a_check(logged_in, monitor):
    # The form was loaded while the monitor was UNKNOWN; a check took it down meanwhile.
    Monitor.objects.filter(pk=monitor.pk).update(
        state="down", consecutive_failures=3, last_checked_at=timezone.now()
    )

    logged_in.post(reverse("monitors:edit", args=[monitor.pk]), form_data(name="Renamed"))

    monitor.refresh_from_db()
    assert monitor.name == "Renamed"
    assert monitor.state == "down"
    assert monitor.consecutive_failures == 3
    assert monitor.last_checked_at is not None


def test_pausing_closes_the_open_incident(logged_in, monitor):
    incident = open_incident(monitor)

    logged_in.post(reverse("monitors:toggle_pause", args=[monitor.pk]))

    incident.refresh_from_db()
    assert incident.resolved_at is not None


def test_dashboard_in_turkish(logged_in, user, monitor):
    user.language = "tr"
    user.save()
    Monitor.objects.filter(pk=monitor.pk).update(state="down")
    open_incident(monitor)

    content = logged_in.get(reverse("home")).content.decode()

    assert "Pano" in content
    assert "Açık olaylar" in content
    assert "Çöktü" in content
