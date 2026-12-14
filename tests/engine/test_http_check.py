"""run_http_check: status and keyword classification."""

import httpx

from pulsewatch.engine.http import run_http_check
from pulsewatch.engine.netguard import NetPolicy
from pulsewatch.engine.types import ErrorType, HttpCheckSpec

from .conftest import PUBLIC_IP, respond

UA = "PulseWatch/0.0.1 (+https://github.com/Seybinrencir/pulsewatch)"


def check(dns, transport, **spec_fields):
    spec_fields.setdefault("url", "https://example.com/")
    spec_fields.setdefault("user_agent", UA)
    return run_http_check(
        HttpCheckSpec(**spec_fields), NetPolicy(), resolver=dns, transport=transport
    )


def test_up_when_status_matches(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, "hello"))

    outcome = check(dns, transport)

    assert outcome.ok is True
    assert outcome.status_code == 200
    assert outcome.response_ms is not None
    assert outcome.error_type is None
    assert outcome.error_detail == ""


def test_down_on_unexpected_status(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(503))

    outcome = check(dns, transport)

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.STATUS
    assert outcome.status_code == 503
    assert outcome.error_detail == "expected status 200, got 503"


def test_custom_expected_status(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(204))

    assert check(dns, transport, expected_status=204).ok is True


def test_keyword_found(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, "<p>All systems go</p>"))

    assert check(dns, transport, keyword="systems go").ok is True


def test_keyword_is_case_sensitive(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, "<p>All systems go</p>"))

    outcome = check(dns, transport, keyword="SYSTEMS GO")

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.KEYWORD
    assert outcome.status_code == 200
    assert outcome.error_detail == "keyword not found in the response"


def test_keyword_beyond_the_first_megabyte_is_not_found(dns, router, transport):
    body = b"x" * (1024 * 1024) + b"needle"
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, body))

    outcome = check(dns, transport, keyword="needle")

    assert outcome.error_type == ErrorType.KEYWORD
    assert "first 1 MB" in outcome.error_detail


def test_keyword_with_non_ascii_text(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(
            200, "Çalışıyor".encode(), {"Content-Type": "text/plain; charset=utf-8"}
        )
    )

    assert check(dns, transport, keyword="Çalışıyor").ok is True


def test_status_is_checked_before_keyword(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(500, "needle"))

    assert check(dns, transport, keyword="needle").error_type == ErrorType.STATUS


def test_sends_user_agent_and_custom_headers(dns, router, transport):
    route = router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    check(dns, transport, headers={"X-Api-Key": "abc", "Host": "evil.example"})

    sent = route.calls.last.request
    assert sent.headers["user-agent"] == UA
    assert sent.headers["x-api-key"] == "abc"
    assert sent.headers["host"] == "example.com"  # user cannot override Host


def test_user_agent_can_be_overridden(dns, router, transport):
    route = router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    check(dns, transport, headers={"user-agent": "Custom/1.0"})

    assert route.calls.last.request.headers["user-agent"] == "Custom/1.0"


def test_post_sends_body(dns, router, transport):
    route = router.post(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    check(dns, transport, method="post", body='{"ping": true}')

    assert route.calls.last.request.content == b'{"ping": true}'


def test_get_never_sends_body(dns, router, transport):
    route = router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    check(dns, transport, body="ignored")

    assert route.calls.last.request.content == b""


def test_head_request(dns, router, transport):
    router.head(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    assert check(dns, transport, method="HEAD").ok is True


def test_network_failure_becomes_an_outcome(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=httpx.ConnectError("refused"))

    outcome = check(dns, transport)

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.REFUSED
    assert outcome.response_ms is None
    assert outcome.status_code is None


def test_timeout_reports_elapsed_time(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=httpx.ReadTimeout("slow"))

    outcome = check(dns, transport)

    assert outcome.error_type == ErrorType.TIMEOUT
    assert outcome.response_ms is not None


def test_blocked_target(dns, router, transport):
    outcome = check(dns, transport, url="http://169.254.169.254/latest/meta-data/")

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.BLOCKED
    assert not router.calls


def test_dns_failure(dns, router, transport):
    outcome = check(dns, transport, url="https://unknown.example/")

    assert outcome.error_type == ErrorType.DNS
