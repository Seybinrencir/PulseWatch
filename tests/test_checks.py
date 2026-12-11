"""checks app: CheckResult and the run_check service. Never touches the network."""

import logging
from datetime import timedelta

import httpx
import pytest
import respx
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from pulsewatch.checks.models import CheckResult
from pulsewatch.checks.services import UnsupportedMonitorType, build_spec, net_policy, run_check
from pulsewatch.engine.types import ErrorType
from pulsewatch.monitors.models import Monitor
from tests.engine.conftest import PUBLIC_IP, FakeResolver, respond

pytestmark = pytest.mark.django_db


@pytest.fixture
def dns():
    resolver = FakeResolver()
    resolver.add("example.com", PUBLIC_IP)
    resolver.add("nas.lan", "192.168.1.20")
    return resolver


@pytest.fixture
def router():
    return respx.Router(assert_all_called=False)


@pytest.fixture
def check(dns, router):
    def _check(monitor):
        return run_check(monitor, resolver=dns, transport=httpx.MockTransport(router.handler))

    return _check


def make_monitor(owner, **kwargs):
    defaults = {"name": "Example", "type": Monitor.Type.HTTP, "url": "https://example.com/"}
    defaults.update(kwargs)
    return Monitor.objects.create(owner=owner, **defaults)


def test_successful_check_is_stored(user, check, router):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, "hello"))
    monitor = make_monitor(user)

    result = check(monitor)

    result.refresh_from_db()
    assert result.monitor == monitor
    assert result.ok is True
    assert result.status_code == 200
    assert result.response_ms is not None
    assert result.error_type == ""
    assert result.error_detail == ""
    monitor.refresh_from_db()
    assert monitor.last_checked_at == result.checked_at


def test_failed_check_is_stored_with_error_code(user, check, router):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(503))
    monitor = make_monitor(user)

    result = check(monitor)

    assert result.ok is False
    assert result.error_type == CheckResult.Error.STATUS
    assert result.get_error_type_display() == "Unexpected status code"
    assert result.error_detail == "expected status 200, got 503"


def test_check_does_not_touch_incident_state(user, check, router):
    # The state machine arrives in phase 3; a single check must not change state yet.
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(500))
    monitor = make_monitor(user)

    check(monitor)

    monitor.refresh_from_db()
    assert monitor.state == Monitor.State.UNKNOWN
    assert monitor.consecutive_failures == 0


def test_check_does_not_overwrite_concurrent_edits(user, check, router):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))
    monitor = make_monitor(user)
    Monitor.objects.filter(pk=monitor.pk).update(name="Renamed meanwhile")

    check(monitor)

    monitor.refresh_from_db()
    assert monitor.name == "Renamed meanwhile"


def test_keyword_monitor_checks_keyword(user, check, router):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, "status: degraded"))
    monitor = make_monitor(user, type=Monitor.Type.KEYWORD, keyword="status: ok")

    result = check(monitor)

    assert result.error_type == CheckResult.Error.KEYWORD


def test_keyword_is_ignored_for_plain_http_monitors(user):
    monitor = make_monitor(user, keyword="left over from an earlier type")

    assert build_spec(monitor).keyword == ""


def test_spec_uses_monitor_settings_and_user_agent(user, settings):
    monitor = make_monitor(
        user,
        method=Monitor.Method.POST,
        body="{}",
        expected_status=201,
        timeout_s=7,
    )

    spec = build_spec(monitor)

    assert spec.url == "https://example.com/"
    assert spec.method == "POST"
    assert spec.body == "{}"
    assert spec.expected_status == 201
    assert spec.timeout_s == 7.0
    assert spec.user_agent == settings.PULSEWATCH_USER_AGENT
    assert spec.user_agent.startswith("PulseWatch/")


def test_user_agent_is_sent(user, check, router, settings):
    route = router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    check(make_monitor(user))

    assert route.calls.last.request.headers["user-agent"] == settings.PULSEWATCH_USER_AGENT


def test_private_targets_are_blocked_by_default(user, check, router):
    result = check(make_monitor(user, url="http://nas.lan/"))

    assert result.ok is False
    assert result.error_type == CheckResult.Error.BLOCKED
    assert not router.calls


def test_private_targets_allowed_by_setting(user, check, router, settings):
    settings.PULSEWATCH_ALLOW_PRIVATE_TARGETS = True
    router.get("http://192.168.1.20/").mock(side_effect=respond(200))

    assert check(make_monitor(user, url="http://nas.lan/")).ok is True


def test_private_targets_allowed_by_allowlist(user, check, router, settings):
    from pulsewatch.engine.netguard import parse_allowlist

    settings.PULSEWATCH_TARGET_ALLOWLIST = parse_allowlist("192.168.1.0/24")
    router.get("http://192.168.1.20/").mock(side_effect=respond(200))

    assert check(make_monitor(user, url="http://nas.lan/")).ok is True


def test_net_policy_defaults():
    policy = net_policy()

    assert policy.allow_private is False
    assert policy.allowlist == ()


@pytest.mark.parametrize("monitor_type", [Monitor.Type.TCP, Monitor.Type.SSL])
def test_tcp_and_ssl_are_not_supported_yet(user, check, monitor_type):
    monitor = make_monitor(user, type=monitor_type, url="", host="example.com", port=443)

    with pytest.raises(UnsupportedMonitorType):
        check(monitor)
    assert not CheckResult.objects.exists()


def test_log_line_has_no_url(user, check, router, caplog):
    router.route().mock(side_effect=respond(200))
    monitor = make_monitor(user, url="https://example.com/hook?token=SECRET-TOKEN")

    with caplog.at_level(logging.INFO, logger="pulsewatch.checks"):
        check(monitor)

    assert f"Checked monitor {monitor.pk}" in caplog.text
    assert "SECRET-TOKEN" not in caplog.text


def test_results_are_ordered_newest_first_and_deleted_with_monitor(user):
    monitor = make_monitor(user)
    now = timezone.now()
    old = CheckResult.objects.create(monitor=monitor, ok=True, checked_at=now - timedelta(1))
    new = CheckResult.objects.create(monitor=monitor, ok=False, checked_at=now)

    assert list(monitor.results.all()) == [new, old]
    assert "ok" in str(old)

    monitor.delete()
    assert not CheckResult.objects.exists()


def test_invalid_allowlist_stops_startup(monkeypatch):
    import importlib

    import config.settings.base as base

    monkeypatch.setenv("PULSEWATCH_TARGET_ALLOWLIST", "10.0.0.0/8,not-a-network")
    with pytest.raises(ImproperlyConfigured, match="PULSEWATCH_TARGET_ALLOWLIST"):
        importlib.reload(base)

    monkeypatch.delenv("PULSEWATCH_TARGET_ALLOWLIST")
    importlib.reload(base)  # restore the module for other tests


def test_error_codes_match_the_engine():
    assert {choice.value for choice in CheckResult.Error} == {e.value for e in ErrorType}
