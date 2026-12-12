"""guarded_request: pinning, redirects, limits and error classification."""

import errno
import gzip
import socket
import ssl
import time

import httpx
import pytest

from pulsewatch.engine import netguard
from pulsewatch.engine.netguard import (
    MAX_BODY_BYTES,
    FetchError,
    NetPolicy,
    guarded_request,
    system_resolver,
)
from pulsewatch.engine.types import ErrorType

from .conftest import PUBLIC_IP, PUBLIC_IP_2, ChunkedStream, respond

POLICY = NetPolicy()


def fetch(url, dns, transport, **kwargs):
    kwargs.setdefault("policy", POLICY)
    kwargs.setdefault("timeout_s", 5)
    method = kwargs.pop("method", "GET")
    return guarded_request(method, url, resolver=dns, transport=transport, **kwargs)


def error_of(url, dns, transport, **kwargs) -> FetchError:
    with pytest.raises(FetchError) as info:
        fetch(url, dns, transport, **kwargs)
    return info.value


# --- Pinning (DNS rebinding protection) -------------------------------------------------


def test_connects_to_validated_ip_with_original_host_and_sni(dns, router, transport):
    route = router.get(f"https://{PUBLIC_IP}/status?x=1").mock(side_effect=respond(200, "ok"))

    result = fetch("https://example.com/status?x=1", dns, transport)

    assert result.status_code == 200
    assert result.body == b"ok"
    sent = route.calls.last.request
    assert sent.headers["host"] == "example.com"
    assert sent.extensions["sni_hostname"] == "example.com"
    assert sent.headers["accept-encoding"] == "identity"
    assert dns.calls == [("example.com", 443)]


def test_plain_http_and_custom_port(dns, router, transport):
    route = router.get(f"http://{PUBLIC_IP}:8080/").mock(side_effect=respond(204))

    fetch("http://example.com:8080/", dns, transport)

    sent = route.calls.last.request
    assert sent.headers["host"] == "example.com:8080"
    assert "sni_hostname" not in sent.extensions
    assert dns.calls == [("example.com", 8080)]


def test_ip_literal_skips_dns(dns, router, transport):
    router.get("https://1.1.1.1/").mock(side_effect=respond(200))

    fetch("https://1.1.1.1/", dns, transport)

    assert dns.calls == []


def test_ipv6_literal(dns, router, transport):
    router.get("https://[2606:4700:4700::1111]/").mock(side_effect=respond(200))

    assert fetch("https://[2606:4700:4700::1111]/", dns, transport).status_code == 200


def test_falls_back_to_next_address_when_connection_fails(dns, router, transport):
    dns.add("example.com", PUBLIC_IP, PUBLIC_IP_2)
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=httpx.ConnectError("refused"))
    router.get(f"https://{PUBLIC_IP_2}/").mock(side_effect=respond(200))

    assert fetch("https://example.com/", dns, transport).status_code == 200


def test_env_proxy_settings_are_ignored(dns, router, transport, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.0.0.1:3128")
    route = router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200))

    fetch("https://example.com/", dns, transport)

    assert route.called


# --- Blocking ------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["ftp://example.com/", "file:///etc/passwd", "gopher://x/"])
def test_only_http_and_https(dns, router, transport, url):
    assert error_of(url, dns, transport).error_type == ErrorType.BLOCKED
    assert not router.calls


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://[::1]:8000/", "http://169.254.169.254/latest/"]
)
def test_blocked_ip_literals(dns, router, transport, url):
    assert error_of(url, dns, transport).error_type == ErrorType.BLOCKED
    assert not router.calls


def test_hostname_resolving_to_private_address_is_blocked(dns, router, transport):
    dns.add("intranet.example.com", "10.0.0.5")

    error = error_of("https://intranet.example.com/", dns, transport)

    assert error.error_type == ErrorType.BLOCKED
    assert "private network" in error.detail
    assert not router.calls


def test_one_bad_record_blocks_the_whole_host(dns, router, transport):
    dns.add("mixed.example.com", PUBLIC_IP, "127.0.0.1")

    error = error_of("https://mixed.example.com/", dns, transport)

    assert error.error_type == ErrorType.BLOCKED
    assert not router.calls


def test_private_target_allowed_when_policy_allows(dns, router, transport):
    dns.add("nas.lan", "192.168.1.20")
    router.get("http://192.168.1.20/").mock(side_effect=respond(200))

    result = fetch("http://nas.lan/", dns, transport, policy=NetPolicy(allow_private=True))

    assert result.status_code == 200


# --- Redirects -----------------------------------------------------------------------


def test_follows_relative_redirect(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/old").mock(
        side_effect=respond(301, headers={"Location": "/new"})
    )
    router.get(f"https://{PUBLIC_IP}/new").mock(side_effect=respond(200, "moved"))

    result = fetch("https://example.com/old", dns, transport)

    assert result.status_code == 200
    assert result.body == b"moved"
    assert result.redirects == 1


def test_redirects_can_be_returned_instead_of_followed(dns, router, transport):
    url = f"https://{PUBLIC_IP}/"
    router.post(url).mock(side_effect=respond(302, headers={"location": "/next"}))

    result = guarded_request(
        "POST",
        "https://example.com/",
        policy=NetPolicy(),
        timeout_s=5,
        content=b"{}",
        max_redirects=0,
        resolver=dns,
        transport=transport,
    )

    assert result.status_code == 302
    assert result.redirects == 0


def test_every_redirect_hop_is_checked(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(302, headers={"Location": "http://169.254.169.254/latest/meta-data"})
    )

    error = error_of("https://example.com/", dns, transport)

    assert error.error_type == ErrorType.BLOCKED
    assert "cloud metadata" in error.detail


def test_redirect_to_hostname_with_private_address_is_blocked(dns, router, transport):
    dns.add("internal.example.com", "172.16.0.10")
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(307, headers={"Location": "https://internal.example.com/admin"})
    )

    assert error_of("https://example.com/", dns, transport).error_type == ErrorType.BLOCKED


def test_redirect_to_other_scheme_is_blocked(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(302, headers={"Location": "file:///etc/passwd"})
    )

    assert error_of("https://example.com/", dns, transport).error_type == ErrorType.BLOCKED


def _redirect_chain(router, length):
    for hop in range(length):
        router.get(f"https://{PUBLIC_IP}/{hop}").mock(
            side_effect=respond(302, headers={"Location": f"/{hop + 1}"})
        )
    router.get(f"https://{PUBLIC_IP}/{length}").mock(side_effect=respond(200, "end"))


def test_five_redirects_are_followed(dns, router, transport):
    _redirect_chain(router, 5)

    result = fetch("https://example.com/0", dns, transport)

    assert result.body == b"end"
    assert result.redirects == 5


def test_more_than_five_redirects_fail(dns, router, transport):
    _redirect_chain(router, 6)

    error = error_of("https://example.com/0", dns, transport)

    assert error.error_type == ErrorType.STATUS
    assert "too many redirects" in error.detail


def test_303_turns_post_into_get_without_body(dns, router, transport):
    router.post(f"https://{PUBLIC_IP}/form").mock(
        side_effect=respond(303, headers={"Location": "/done"})
    )
    done = router.get(f"https://{PUBLIC_IP}/done").mock(side_effect=respond(200))

    fetch("https://example.com/form", dns, transport, method="POST", content=b"a=1")

    assert done.calls.last.request.content == b""


def test_307_keeps_method_and_body(dns, router, transport):
    router.post(f"https://{PUBLIC_IP}/a").mock(side_effect=respond(307, headers={"Location": "/b"}))
    target = router.post(f"https://{PUBLIC_IP}/b").mock(side_effect=respond(200))

    fetch("https://example.com/a", dns, transport, method="POST", content=b"payload")

    assert target.calls.last.request.content == b"payload"


def test_credentials_are_dropped_on_cross_origin_redirect(dns, router, transport):
    dns.add("other.example.org", PUBLIC_IP_2)
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(302, headers={"Location": "https://other.example.org/"})
    )
    target = router.get(f"https://{PUBLIC_IP_2}/").mock(side_effect=respond(200))

    fetch(
        "https://example.com/",
        dns,
        transport,
        headers={"Authorization": "Bearer secret", "X-Custom": "kept"},
    )

    sent = target.calls.last.request
    assert "authorization" not in sent.headers
    assert sent.headers["x-custom"] == "kept"
    assert sent.headers["host"] == "other.example.org"


def test_credentials_are_kept_on_same_origin_redirect(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(302, headers={"Location": "/b"}))
    target = router.get(f"https://{PUBLIC_IP}/b").mock(side_effect=respond(200))

    fetch("https://example.com/", dns, transport, headers={"Authorization": "Bearer secret"})

    assert target.calls.last.request.headers["authorization"] == "Bearer secret"


def test_redirect_without_location_is_returned_as_is(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(302))

    assert fetch("https://example.com/", dns, transport).status_code == 302


# --- Body limits ---------------------------------------------------------------------


def test_body_is_capped_at_one_megabyte(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/big").mock(
        side_effect=respond(200, b"x" * (3 * MAX_BODY_BYTES))
    )

    result = fetch("https://example.com/big", dns, transport)

    assert len(result.body) == MAX_BODY_BYTES
    assert result.truncated is True


def test_body_exactly_at_the_limit_is_not_truncated(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=respond(200, b"x" * MAX_BODY_BYTES))

    result = fetch("https://example.com/", dns, transport)

    assert len(result.body) == MAX_BODY_BYTES
    assert result.truncated is False


def test_gzip_body_is_decoded_when_server_ignores_identity(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(200, gzip.compress(b"hello world"), {"Content-Encoding": "gzip"})
    )

    assert fetch("https://example.com/", dns, transport).body == b"hello world"


def test_gzip_bomb_is_capped(dns, router, transport):
    bomb = gzip.compress(b"\0" * (20 * MAX_BODY_BYTES))
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(200, bomb, {"Content-Encoding": "gzip"})
    )

    result = fetch("https://example.com/", dns, transport)

    assert len(result.body) == MAX_BODY_BYTES
    assert result.truncated is True


def test_body_charset_is_used_for_text(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=respond(
            200, "Grüße".encode("latin-1"), {"Content-Type": "text/html; charset=iso-8859-1"}
        )
    )

    assert fetch("https://example.com/", dns, transport).text() == "Grüße"


# --- Error classification ------------------------------------------------------------


def test_connection_refused(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=httpx.ConnectError("[Errno 111] Connection refused")
    )

    error = error_of("https://example.com/", dns, transport)

    assert error.error_type == ErrorType.REFUSED
    assert "Connection refused" in error.detail


class RaisingTransport(httpx.BaseTransport):
    """Raises `exc_type(...) from cause`, as httpx does (respx would drop the cause)."""

    def __init__(self, exc_type: type[httpx.HTTPError], cause: BaseException) -> None:
        self.exc_type = exc_type
        self.cause = cause

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise self.exc_type("failed", request=request) from self.cause


def _winerror(code: int, message: str) -> OSError:
    error = OSError(code, message)
    error.winerror = code  # set by Windows; simulated here so the test runs anywhere
    return error


@pytest.mark.parametrize(
    ("exc_type", "cause", "detail"),
    [
        (httpx.ConnectError, ConnectionRefusedError(errno.ECONNREFUSED, "x"), "connection refused"),
        (httpx.ConnectError, OSError(errno.EHOSTUNREACH, "x"), "host unreachable"),
        # Localized Windows messages are replaced by fixed English text.
        (
            httpx.ConnectError,
            _winerror(10054, "Varolan bir bağlantı kapatıldı"),
            "connection reset",
        ),
        (httpx.ReadError, _winerror(10054, "Varolan bir bağlantı kapatıldı"), "connection reset"),
        (httpx.ConnectError, OSError(9999, "bilinmeyen hata"), "socket error 9999"),
    ],
)
def test_socket_errors_have_stable_english_details(dns, exc_type, cause, detail):
    error = error_of("https://example.com/", dns, RaisingTransport(exc_type, cause))

    assert error.error_type == ErrorType.REFUSED
    assert detail in error.detail
    assert error.detail.isascii()


def test_non_ascii_message_without_errno_falls_back_to_class_name(dns, router, transport):
    router.route().mock(side_effect=httpx.ConnectError("bağlantı başarısız"))

    error = error_of("https://example.com/", dns, transport)

    assert error.detail == "connection failed: ConnectError"


def test_system_resolver_hides_localized_messages(monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror(11001, "Böyle bir ana bilgisayar bilinmiyor")

    monkeypatch.setattr(socket, "getaddrinfo", fail)

    with pytest.raises(FetchError) as info:
        system_resolver("nope.example", 443, 1)

    assert info.value.detail == "DNS lookup for nope.example failed: gaierror"


class TLSFailingTransport(httpx.BaseTransport):
    """Fails like httpx does on a bad certificate: ConnectError caused by an SSL error.

    Not built with respx: respx replaces the exception's __cause__, which is exactly
    what netguard inspects.
    """

    def __init__(self, error: ssl.SSLError) -> None:
        self.error = error
        self.hosts: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.hosts.append(request.url.host)
        raise httpx.ConnectError("TLS failed", request=request) from self.error


def test_tls_certificate_failure(dns):
    dns.add("example.com", PUBLIC_IP, PUBLIC_IP_2)
    cause = ssl.SSLCertVerificationError(1, "certificate verify failed")
    cause.verify_message = "certificate has expired"
    transport = TLSFailingTransport(cause)

    error = error_of("https://example.com/", dns, transport)

    assert error.error_type == ErrorType.TLS
    assert error.detail == "certificate verification failed: certificate has expired"
    assert transport.hosts == [PUBLIC_IP]  # a TLS failure is not retried on another address


def test_tls_handshake_failure(dns):
    cause = ssl.SSLError(1, "handshake failure")
    cause.reason = "SSLV3_ALERT_HANDSHAKE_FAILURE"
    transport = TLSFailingTransport(cause)

    error = error_of("https://example.com/", dns, transport)

    assert error.error_type == ErrorType.TLS
    assert error.detail == "TLS handshake failed: SSLV3_ALERT_HANDSHAKE_FAILURE"


@pytest.mark.parametrize(
    ("exc", "text"),
    [(httpx.ConnectTimeout, "could not connect"), (httpx.ReadTimeout, "no complete response")],
)
def test_timeouts(dns, router, transport, exc, text):
    router.get(f"https://{PUBLIC_IP}/").mock(side_effect=exc("timed out"))

    error = error_of("https://example.com/", dns, transport)

    assert error.error_type == ErrorType.TIMEOUT
    assert text in error.detail


def test_total_time_is_bounded_while_reading_the_body(dns, router, transport):
    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(50):
                time.sleep(0.02)
                yield b"x"

    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=lambda request: httpx.Response(200, stream=SlowStream())
    )

    started = time.monotonic()
    error = error_of("https://example.com/", dns, transport, timeout_s=0.1)

    assert error.error_type == ErrorType.TIMEOUT
    assert time.monotonic() - started < 0.5


def test_dropped_connection_after_connect(dns, router, transport):
    router.get(f"https://{PUBLIC_IP}/").mock(
        side_effect=httpx.RemoteProtocolError("Server disconnected")
    )

    assert error_of("https://example.com/", dns, transport).error_type == ErrorType.REFUSED


def test_unknown_host(dns, router, transport):
    error = error_of("https://does-not-exist.example/", dns, transport)

    assert error.error_type == ErrorType.DNS


def test_error_detail_never_contains_path_or_query(dns, router, transport):
    url = "https://example.com/bot123456:SECRET-TOKEN/sendMessage?chat_id=42&key=SECRET-KEY"
    for side_effect in (httpx.ConnectError("refused"), httpx.ReadTimeout("slow")):
        router.routes.clear()
        router.route().mock(side_effect=side_effect)

        detail = error_of(url, dns, transport).detail

        assert "SECRET" not in detail
        assert "sendMessage" not in detail


def test_redirect_loop_detail_never_contains_location(dns, router, transport):
    router.route().mock(side_effect=respond(302, headers={"Location": "/loop?token=SECRET"}))

    error = error_of("https://example.com/", dns, transport)

    assert "SECRET" not in error.detail


# --- System resolver -----------------------------------------------------------------


def _addrinfo(*addresses):
    return [
        (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443))
        for a in addresses
    ]


def test_system_resolver_dedupes_and_strips_zone_ids(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: _addrinfo("93.184.216.34", "93.184.216.34", "fe80::1%eth0"),
    )

    assert system_resolver("example.com", 443, 1) == ["93.184.216.34", "fe80::1"]


def test_system_resolver_failure_is_dns_error(monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail)

    with pytest.raises(FetchError) as info:
        system_resolver("nope.example", 443, 1)

    assert info.value.error_type == ErrorType.DNS
    assert "Name or service not known" in info.value.detail


def test_system_resolver_times_out(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: time.sleep(0.5) or [])

    with pytest.raises(FetchError) as info:
        system_resolver("slow.example", 443, 0.05)

    assert info.value.error_type == ErrorType.TIMEOUT


def test_system_resolver_without_records(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])

    with pytest.raises(FetchError) as info:
        system_resolver("empty.example", 443, 1)

    assert info.value.error_type == ErrorType.DNS


def test_dns_pool_is_recreated_after_fork(monkeypatch):
    pool = netguard._get_dns_pool()
    monkeypatch.setattr(netguard.os, "getpid", lambda: -1)

    assert netguard._get_dns_pool() is not pool


def test_default_transport_is_used_without_injection(monkeypatch):
    # Smoke test of the real HTTPTransport wiring: an unroutable target is blocked
    # before any connection is attempted.
    with pytest.raises(FetchError) as info:
        guarded_request("GET", "http://127.0.0.1/", policy=POLICY, timeout_s=1)

    assert info.value.error_type == ErrorType.BLOCKED


def test_chunked_stream_helper_streams():
    assert list(ChunkedStream(b"abcdef", 4)) == [b"abcd", b"ef"]
