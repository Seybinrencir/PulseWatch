"""run_dns_check: records of a type pass, everything else is a classified failure.

`lookup` replaces the network: it returns records in the form of `record_text`, or raises
what dnspython raises.
"""

import errno

import dns.message
import dns.name
import dns.rdata
import dns.rdataclass
import dns.rdatatype
import dns.resolver
import dns.rrset
import pytest

from pulsewatch.engine import dns as dns_check
from pulsewatch.engine.dns import normalize_answer, record_text, run_dns_check
from pulsewatch.engine.netguard import NetPolicy
from pulsewatch.engine.types import DnsCheckSpec, ErrorType


class FakeLookup:
    def __init__(self, records=(), error=None):
        self.records = list(records)
        self.error = error
        self.calls = []

    def __call__(self, name, record_type, server, timeout_s):
        self.calls.append((name, record_type, server, timeout_s))
        if self.error is not None:
            raise self.error
        return self.records


def check(lookup, policy=None, **spec_fields):
    spec = DnsCheckSpec(**{"name": "example.com", **spec_fields})
    return run_dns_check(spec, policy or NetPolicy(), lookup=lookup)


def servfail(server="Do53:192.0.2.53@53"):
    request = dns.message.make_query("example.com.", "A")
    return dns.resolver.NoNameservers(
        request=request, errors=[(server, False, 53, "SERVFAIL", None)]
    )


# --- Answers -------------------------------------------------------------------------------


def test_records_found():
    lookup = FakeLookup(["93.184.216.34"])

    outcome = check(lookup, timeout_s=5.0)

    assert outcome.ok is True
    assert outcome.response_ms is not None
    assert outcome.error_type is None
    assert outcome.status_code is None
    assert lookup.calls == [("example.com", "A", None, 5.0)]  # None: the system's servers


def test_the_name_is_asked_in_the_form_of_dns():
    lookup = FakeLookup(["93.184.216.34"])

    check(lookup, name="Bücher.Example.")

    assert lookup.calls[0][0] == "xn--bcher-kva.example"


def test_an_invalid_name_is_not_asked():
    lookup = FakeLookup(["93.184.216.34"])

    outcome = check(lookup, name="not a name")

    assert outcome.error_type == ErrorType.DNS
    assert outcome.error_detail == "invalid name"
    assert lookup.calls == []


def test_no_records_of_the_type():
    outcome = check(FakeLookup([]), record_type="MX")

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.DNS
    assert outcome.error_detail == "example.com has no MX records"
    assert outcome.response_ms is not None


@pytest.mark.parametrize(
    ("record_type", "records", "expected"),
    [
        ("A", ["93.184.216.35", "93.184.216.34"], "93.184.216.34"),
        ("A", ["93.184.216.34"], " 93.184.216.34 "),
        ("AAAA", ["2001:db8::1"], "2001:DB8:0::0001"),
        ("CNAME", ["www.example.com"], "WWW.Example.COM."),
        ("CNAME", ["xn--bcher-kva.example"], "bücher.example"),
        ("NS", ["a.iana-servers.net", "b.iana-servers.net"], "b.iana-servers.net"),
        ("MX", ["10 mail.example.com"], "10 mail.example.com"),
        ("MX", ["10 mail.example.com", "20 backup.example.com"], "backup.example.com."),
        ("TXT", ["v=spf1 -all"], "v=spf1 -all"),
        ("TXT", ["v=spf1 -all"], '"v=spf1 -all"'),
    ],
)
def test_expected_answer_found(record_type, records, expected):
    outcome = check(FakeLookup(records), record_type=record_type, expected=expected)

    assert outcome.ok is True


@pytest.mark.parametrize(
    ("record_type", "records", "expected"),
    [
        ("A", ["93.184.216.34"], "93.184.216.35"),
        ("MX", ["10 mail.example.com"], "20 mail.example.com"),
        ("TXT", ["v=spf1 -all"], "v=spf1 ~all"),
        ("CNAME", ["www.example.com"], "example.com"),
        ("A", ["93.184.216.34"], "not an address"),  # the form does not let it in
    ],
)
def test_expected_answer_missing(record_type, records, expected):
    outcome = check(FakeLookup(records), record_type=record_type, expected=expected)

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.DNS_MISMATCH
    assert outcome.response_ms is not None


def test_a_mismatch_names_what_was_found():
    lookup = FakeLookup(["93.184.216.34", "93.184.216.35"])

    outcome = check(lookup, expected="192.0.2.1")

    assert outcome.error_detail == "expected 192.0.2.1, got 93.184.216.34, 93.184.216.35"


def test_long_answers_are_cut():
    lookup = FakeLookup(["x" * 400], error=None)

    outcome = check(lookup, record_type="TXT", expected="y")

    assert len(outcome.error_detail) == 300


# --- Failures --------------------------------------------------------------------------


def test_name_does_not_exist():
    error = dns.resolver.NXDOMAIN(qnames=[dns.name.from_text("example.com")], responses={})

    outcome = check(FakeLookup(error=error))

    assert outcome.error_type == ErrorType.DNS
    assert outcome.error_detail == "example.com does not exist (NXDOMAIN)"
    assert outcome.response_ms is not None


def test_timeout():
    error = dns.resolver.LifetimeTimeout(timeout=3.0, errors=[])

    outcome = check(FakeLookup(error=error), timeout_s=3.0)

    assert outcome.error_type == ErrorType.TIMEOUT
    assert outcome.error_detail == "no DNS answer within 3s"
    assert outcome.response_ms is not None


@pytest.mark.parametrize(
    ("server", "shown"),
    [("Do53:192.0.2.53@53", "192.0.2.53"), ("Do53:2001:db8::53@53", "2001:db8::53")],
)
def test_server_failure(server, shown):
    outcome = check(FakeLookup(error=servfail(server)))

    assert outcome.error_type == ErrorType.DNS
    assert outcome.error_detail == f"the DNS server {shown} answered SERVFAIL"
    assert outcome.response_ms is not None  # it answered


def test_server_unreachable():
    request = dns.message.make_query("example.com.", "A")
    refused = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
    error = dns.resolver.NoNameservers(
        request=request, errors=[("Do53:192.0.2.53@53", False, 53, refused, None)]
    )

    outcome = check(FakeLookup(error=error))

    assert outcome.error_type == ErrorType.DNS
    assert outcome.error_detail == (
        "the DNS server 192.0.2.53 could not be reached: connection refused"
    )
    assert outcome.response_ms is None


def test_server_sent_garbage():
    request = dns.message.make_query("example.com.", "A")
    error = dns.resolver.NoNameservers(
        request=request,
        errors=[("Do53:192.0.2.53@53", False, 53, dns.message.ShortHeader(), None)],
    )

    outcome = check(FakeLookup(error=error))

    assert outcome.error_detail == "the DNS server 192.0.2.53 sent an invalid answer (ShortHeader)"


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (dns.resolver.NoResolverConfiguration(), "no DNS server is configured on this system"),
        (dns.resolver.YXDOMAIN(), "example.com is too long after DNAME substitution (YXDOMAIN)"),
        (dns.resolver.NoMetaqueries(), "the lookup failed (NoMetaqueries)"),
    ],
)
def test_other_failures(error, detail):
    outcome = check(FakeLookup(error=error))

    assert outcome.error_type == ErrorType.DNS
    assert outcome.error_detail == detail


# --- The DNS server (netguard) -------------------------------------------------------------


def test_the_server_is_asked_by_its_address():
    lookup = FakeLookup(["93.184.216.34"])

    outcome = check(lookup, server=" 2606:4700:4700:0::1111 ")

    assert outcome.ok is True
    assert lookup.calls[0][2] == "2606:4700:4700::1111"


@pytest.mark.parametrize(
    ("server", "detail"),
    [
        ("127.0.0.1", "DNS server 127.0.0.1 is not an allowed target (loopback)"),
        ("169.254.169.254", "DNS server 169.254.169.254 is not an allowed target (cloud metadata)"),
        ("192.168.1.1", "DNS server 192.168.1.1 is not an allowed target (private network)"),
        ("dns.example.com", "the DNS server must be an IP address"),
        ("https://dns.example.com/dns-query", "the DNS server must be an IP address"),
    ],
)
def test_blocked_server(server, detail):
    lookup = FakeLookup(["93.184.216.34"])

    outcome = check(lookup, server=server)

    assert outcome.error_type == ErrorType.BLOCKED
    assert outcome.error_detail == detail
    assert lookup.calls == []


def test_a_private_server_when_allowed():
    lookup = FakeLookup(["10.0.0.5"])

    outcome = check(lookup, NetPolicy(allow_private=True), server="192.168.1.1")

    assert outcome.ok is True
    assert lookup.calls[0][2] == "192.168.1.1"


# --- Records as text ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record_type", "text", "expected"),
    [
        ("A", "93.184.216.34", "93.184.216.34"),
        ("AAAA", "2001:DB8:0:0:0:0:0:1", "2001:db8::1"),
        ("CNAME", "WWW.Example.COM.", "www.example.com"),
        ("NS", "a.iana-servers.net.", "a.iana-servers.net"),
        ("MX", "10 Mail.Example.com.", "10 mail.example.com"),
        (
            "TXT",
            '"v=spf1 " "include:_spf.example.com -all"',
            "v=spf1 include:_spf.example.com -all",
        ),
    ],
)
def test_record_text(record_type, text, expected):
    record = dns.rdata.from_text(dns.rdataclass.IN, dns.rdatatype.from_text(record_type), text)

    assert record_text(record) == expected


def test_record_text_of_other_types():
    record = dns.rdata.from_text(dns.rdataclass.IN, dns.rdatatype.CAA, '0 issue "letsencrypt.org"')

    assert record_text(record) == '0 issue "letsencrypt.org"'


@pytest.mark.parametrize(
    ("record_type", "text"),
    [
        ("A", "2001:db8::1"),
        ("A", "example.com"),
        ("AAAA", "93.184.216.34"),
        ("CNAME", "93.184.216.34"),
        ("CNAME", "not a name"),
        ("MX", "10 20 mail.example.com"),
        ("MX", "x mail.example.com"),
        ("MX", "70000 mail.example.com"),
        ("TXT", '""'),
        ("TXT", "   "),
        ("SRV", "0 5 5060 sip.example.com"),
    ],
)
def test_impossible_answers(record_type, text):
    with pytest.raises(ValueError):
        normalize_answer(record_type, text)


# --- Asking a DNS server ----------------------------------------------------------------------


def answer(name, record_type, *records):
    query = dns.message.make_query(f"{name}.", record_type)
    response = dns.message.make_response(query)
    if records:
        response.answer.append(dns.rrset.from_text(f"{name}.", 300, "IN", record_type, *records))
    response = dns.message.from_wire(response.to_wire())  # as it comes from the network
    return dns.resolver.Answer(
        dns.name.from_text(name),
        dns.rdatatype.from_text(record_type),
        dns.rdataclass.IN,
        response,
    )


class FakeResolver:
    """Records how dns.resolver.Resolver is set up and asked."""

    made = []

    def __init__(self, configure=True):
        self.configure = configure
        self.nameservers = ["192.0.2.1"] if configure else []
        self.calls = []
        self.edns = None
        FakeResolver.made.append(self)

    def use_edns(self, edns, ednsflags, payload):
        self.edns = (edns, ednsflags, payload)

    def resolve(self, qname, rdtype, **kwargs):
        self.calls.append((qname, rdtype, kwargs))
        return answer(
            "example.com",
            "MX",
            "20 backup.example.com.",
            "10 mail.example.com.",
            "5 first.example.com.",
        )


@pytest.fixture
def resolver(monkeypatch):
    FakeResolver.made = []
    monkeypatch.setattr(dns_check.dns.resolver, "Resolver", FakeResolver)
    return FakeResolver


def test_resolve_sorts_other_records_as_text(resolver, monkeypatch):
    addresses = ("93.184.216.35", "93.184.216.34")
    monkeypatch.setattr(
        resolver, "resolve", lambda self, *a, **k: answer("example.com", "A", *addresses)
    )

    assert dns_check.resolve("example.com", "A", None, 4.0) == ["93.184.216.34", "93.184.216.35"]


def test_resolve_asks_the_given_server(resolver):
    records = dns_check.resolve("example.com", "MX", "192.0.2.53", 4.0)

    # By preference, not as text: the server may send them in any order.
    assert records == ["5 first.example.com", "10 mail.example.com", "20 backup.example.com"]
    (made,) = resolver.made
    assert made.configure is False
    assert made.nameservers == ["192.0.2.53"]
    assert (made.timeout, made.lifetime) == (4.0, 4.0)
    assert made.edns == (0, 0, 1232)
    qname, rdtype, kwargs = made.calls[0]
    assert qname == dns.name.from_text("example.com.")
    assert qname.is_absolute()
    assert rdtype == "MX"
    assert kwargs == {"search": False, "raise_on_no_answer": False}


def test_resolve_asks_the_system_servers(resolver):
    dns_check.resolve("example.com", "MX", None, 4.0)

    (made,) = resolver.made
    assert made.configure is True
    assert made.nameservers == ["192.0.2.1"]


def test_resolve_without_records(monkeypatch):
    class Empty(FakeResolver):
        def resolve(self, qname, rdtype, **kwargs):
            return answer("example.com", "MX")

    monkeypatch.setattr(dns_check.dns.resolver, "Resolver", Empty)

    assert dns_check.resolve("example.com", "MX", None, 4.0) == []
