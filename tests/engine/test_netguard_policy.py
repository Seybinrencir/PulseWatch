"""netguard IP rules, table-driven (AGENTS.md 5.3)."""

import ipaddress

import pytest

from pulsewatch.engine.netguard import NetPolicy, ip_block_reason, parse_allowlist

DEFAULT = NetPolicy()
ALLOW_PRIVATE = NetPolicy(allow_private=True)
ALLOW_EVERYTHING_LISTED = NetPolicy(
    allow_private=True,
    allowlist=parse_allowlist("0.0.0.0/0, ::/0"),
)


@pytest.mark.parametrize(
    ("address", "reason"),
    [
        ("127.0.0.1", "loopback"),
        ("127.8.9.10", "loopback"),
        ("::1", "loopback"),
        ("169.254.169.254", "cloud metadata"),
        ("169.254.10.1", "link-local"),
        ("fe80::1", "link-local"),
        ("0.0.0.0", "unspecified"),
        ("::", "unspecified"),
        ("224.0.0.1", "multicast"),
        ("ff02::1", "multicast"),
        ("fd00:ec2::254", "cloud metadata"),
        ("100.100.100.200", "cloud metadata"),
        # IPv4 hidden inside IPv6 is unwrapped before the check.
        ("::ffff:127.0.0.1", "loopback"),
        ("::ffff:169.254.169.254", "cloud metadata"),
        ("64:ff9b::7f00:1", "loopback"),  # NAT64 form of 127.0.0.1
        ("2002:7f00:1::1", "loopback"),  # 6to4 form of 127.0.0.1
        # A zone does not make it another address.
        ("fd00:ec2::254%1", "cloud metadata"),
        ("::1%eth0", "loopback"),
    ],
)
def test_always_blocked_whatever_the_settings(address, reason):
    ip = ipaddress.ip_address(address)

    assert ip_block_reason(ip, DEFAULT) == reason
    assert ip_block_reason(ip, ALLOW_PRIVATE) == reason
    assert ip_block_reason(ip, ALLOW_EVERYTHING_LISTED) == reason


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.1",
        "10.255.255.254",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.10",
        "100.64.0.1",
        "fc00::1",
        "fd12:3456::1",
        "::ffff:10.1.2.3",
    ],
)
def test_private_networks_blocked_by_default_and_allowed_when_enabled(address):
    ip = ipaddress.ip_address(address)

    assert ip_block_reason(ip, DEFAULT) == "private network"
    assert ip_block_reason(ip, ALLOW_PRIVATE) is None


def test_allowlist_opens_only_the_listed_private_range():
    policy = NetPolicy(allowlist=parse_allowlist("192.168.1.0/24"))

    assert ip_block_reason(ipaddress.ip_address("192.168.1.5"), policy) is None
    assert ip_block_reason(ipaddress.ip_address("192.168.2.5"), policy) == "private network"
    assert ip_block_reason(ipaddress.ip_address("10.0.0.1"), policy) == "private network"


def test_allowlist_cannot_open_loopback_or_metadata():
    policy = NetPolicy(allowlist=parse_allowlist("127.0.0.0/8 169.254.0.0/16"))

    assert ip_block_reason(ipaddress.ip_address("127.0.0.1"), policy) == "loopback"
    assert ip_block_reason(ipaddress.ip_address("169.254.169.254"), policy) == "cloud metadata"


@pytest.mark.parametrize(
    "address",
    ["192.0.2.1", "198.51.100.7", "203.0.113.9", "198.18.0.1", "240.0.0.1", "255.255.255.255"],
)
def test_other_non_public_ranges_are_blocked_unless_allowlisted(address):
    ip = ipaddress.ip_address(address)

    assert ip_block_reason(ip, DEFAULT) == "reserved"
    assert ip_block_reason(ip, ALLOW_PRIVATE) == "reserved"
    allowlisted = NetPolicy(allowlist=parse_allowlist(f"{address}/32"))
    assert ip_block_reason(ip, allowlisted) is None


@pytest.mark.parametrize(
    "address",
    ["93.184.216.34", "1.1.1.1", "8.8.8.8", "172.32.0.1", "2606:4700:4700::1111"],
)
def test_public_internet_is_allowed(address):
    assert ip_block_reason(ipaddress.ip_address(address), DEFAULT) is None


def test_parse_allowlist_accepts_commas_spaces_and_hosts():
    networks = parse_allowlist(" 10.0.0.0/8,192.168.1.5  fd00::/8 ")

    assert [str(n) for n in networks] == ["10.0.0.0/8", "192.168.1.5/32", "fd00::/8"]
    assert parse_allowlist("") == ()
    assert parse_allowlist(["10.0.0.0/24"]) == (ipaddress.ip_network("10.0.0.0/24"),)


def test_parse_allowlist_rejects_garbage():
    with pytest.raises(ValueError):
        parse_allowlist("10.0.0.0/8, not-a-network")
