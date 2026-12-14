"""guarded_connect and normalize_host: what TCP and SSL checks are built on."""

import errno
import socket

import pytest

from pulsewatch.engine import netguard
from pulsewatch.engine.netguard import FetchError, NetPolicy, guarded_connect, normalize_host
from pulsewatch.engine.types import ErrorType

from .conftest import PUBLIC_IP, PUBLIC_IP_2


class FakeConnector:
    """Records every attempt; addresses in `failures` raise instead of connecting."""

    def __init__(self, failures=None):
        self.failures = failures or {}
        self.calls = []

    def __call__(self, ip, port, timeout_s):
        self.calls.append((str(ip), port))
        if str(ip) in self.failures:
            raise self.failures[str(ip)]
        return socket.socket()


def connect(host, dns, connector, *, port=5432, policy=None, timeout_s=5):
    guarded_connect(
        host,
        port,
        policy=policy or NetPolicy(),
        timeout_s=timeout_s,
        resolver=dns,
        connector=connector,
    ).close()


def error_of(host, dns, connector, **kwargs) -> FetchError:
    with pytest.raises(FetchError) as info:
        connect(host, dns, connector, **kwargs)
    return info.value


def test_connects_to_the_validated_ip(dns):
    connector = FakeConnector()

    connect("Example.com.", dns, connector)

    assert dns.calls == [("example.com", 5432)]
    assert connector.calls == [(PUBLIC_IP, 5432)]


def test_ip_addresses_skip_dns(dns):
    connector = FakeConnector()

    connect("1.1.1.1", dns, connector)
    connect("[2606:4700:4700::1111]", dns, connector)

    assert dns.calls == []
    assert connector.calls == [("1.1.1.1", 5432), ("2606:4700:4700::1111", 5432)]


def test_falls_back_to_the_next_address(dns):
    dns.add("example.com", PUBLIC_IP, PUBLIC_IP_2)
    connector = FakeConnector({PUBLIC_IP: ConnectionRefusedError(errno.ECONNREFUSED, "x")})

    connect("example.com", dns, connector)

    assert connector.calls == [(PUBLIC_IP, 5432), (PUBLIC_IP_2, 5432)]


def test_no_address_accepts(dns):
    dns.add("example.com", PUBLIC_IP, PUBLIC_IP_2)
    connector = FakeConnector(
        {
            PUBLIC_IP: OSError(errno.ENETUNREACH, "x"),
            PUBLIC_IP_2: ConnectionRefusedError(errno.ECONNREFUSED, "x"),
        }
    )

    error = error_of("example.com", dns, connector)

    assert error.error_type == ErrorType.REFUSED
    assert error.detail == "connection failed: connection refused"


def test_connect_timeout(dns):
    error = error_of("example.com", dns, FakeConnector({PUBLIC_IP: TimeoutError("timed out")}))

    assert error.error_type == ErrorType.TIMEOUT
    assert error.detail == "could not connect within 5s"


def test_dns_lookup_counts_towards_the_timeout(dns):
    connector = FakeConnector()

    error = error_of("example.com", dns, connector, timeout_s=0)

    assert error.error_type == ErrorType.TIMEOUT
    assert connector.calls == []


def test_unknown_host(dns):
    assert error_of("nope.example", dns, FakeConnector()).error_type == ErrorType.DNS


@pytest.mark.parametrize("records", [[], ["not-an-ip"]])
def test_unusable_dns_answers(dns, records):
    dns.add("example.com", *records)

    assert error_of("example.com", dns, FakeConnector()).error_type == ErrorType.DNS


@pytest.mark.parametrize(
    ("host", "address", "reason"),
    [
        ("127.0.0.1", None, "loopback"),
        ("169.254.169.254", None, "cloud metadata"),
        ("[::1]", None, "loopback"),
        ("db.internal", "10.0.0.5", "private network"),
        ("rebind.example", "127.0.0.1", "loopback"),
    ],
)
def test_disallowed_targets_are_never_contacted(dns, host, address, reason):
    if address:
        dns.add(host, address)
    connector = FakeConnector()

    error = error_of(host, dns, connector)

    assert error.error_type == ErrorType.BLOCKED
    assert reason in error.detail
    assert connector.calls == []


def test_one_bad_address_blocks_the_whole_host(dns):
    dns.add("mixed.example", PUBLIC_IP, "127.0.0.1")
    connector = FakeConnector()

    assert error_of("mixed.example", dns, connector).error_type == ErrorType.BLOCKED
    assert connector.calls == []


def test_private_targets_can_be_allowed(dns):
    dns.add("db.internal", "10.0.0.5")
    connector = FakeConnector()

    connect("db.internal", dns, connector, policy=NetPolicy(allow_private=True))

    assert connector.calls == [("10.0.0.5", 5432)]


def test_the_real_connector_gets_an_ip_address(dns, monkeypatch):
    calls = []

    def create_connection(address, timeout):
        calls.append((address, timeout))
        return socket.socket()

    monkeypatch.setattr(netguard.socket, "create_connection", create_connection)

    connect("example.com", dns, None)

    ((address, timeout),) = calls
    assert address == (PUBLIC_IP, 5432)
    assert 0 < timeout <= 5


# --- Host names ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "normalized"),
    [
        ("example.com", "example.com"),
        ("Example.COM.", "example.com"),
        ("münchen.de", "xn--mnchen-3ya.de"),
        ("redis", "redis"),
        ("my_db", "my_db"),
        ("a" * 63 + ".example", "a" * 63 + ".example"),
        ("192.168.1.5", "192.168.1.5"),
        ("2606:4700::1111", "2606:4700::1111"),
        ("[2606:4700::1111]", "2606:4700::1111"),
    ],
)
def test_normalize_host(host, normalized):
    assert normalize_host(host) == normalized
    assert normalize_host(normalized) == normalized


@pytest.mark.parametrize(
    "host",
    [
        "",
        ".",
        "https://example.com",
        "example.com/path",
        "example.com:443",
        "user@example.com",
        "two words",
        "a..b",
        "-example.com",
        "example-.com",
        "1.2.3.999",
        "a" * 64 + ".example",
        ".".join(["a" * 60] * 5),
        "line\nbreak",
    ],
)
def test_normalize_host_rejects_anything_else(dns, host):
    with pytest.raises(ValueError, match="not a host name or IP address"):
        normalize_host(host)

    connector = FakeConnector()
    assert error_of(host, dns, connector).error_type == ErrorType.BLOCKED
    assert connector.calls == []
