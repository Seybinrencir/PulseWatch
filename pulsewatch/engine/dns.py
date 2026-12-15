"""DNS record checks: does a name have records of a type, and the expected one among them?"""

import ipaddress
import time
from collections.abc import Callable, Sequence

import dns.exception
import dns.name
import dns.rdata
import dns.rdtypes.IN.A
import dns.rdtypes.IN.AAAA
import dns.rdtypes.mxbase
import dns.rdtypes.nsbase
import dns.rdtypes.txtbase
import dns.resolver

from .netguard import (
    FetchError,
    NetPolicy,
    elapsed_ms,
    guarded_nameserver,
    normalize_host,
    socket_error_reason,
)
from .types import CheckOutcome, DnsCheckSpec, ErrorType, truncate_detail

RECORD_TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "TXT")
# Large enough for most TXT records without falling back to TCP, small enough not to be
# fragmented (the value of DNS Flag Day 2020).
EDNS_PAYLOAD = 1232

#: (name, record type, IP address of the DNS server or None for the system's, timeout_s)
#: -> the records in the form of `record_text`. Raises dnspython's exceptions.
Lookup = Callable[[str, str, str | None, float], Sequence[str]]


def run_dns_check(
    spec: DnsCheckSpec, policy: NetPolicy, *, lookup: Lookup | None = None
) -> CheckOutcome:
    """Run one DNS check. Never raises for network problems: they become outcomes.

    The check passes when the name has at least one record of the type and, if `expected`
    is set, one of them is that value (compared in the form of `normalize_answer`; for MX
    records the host alone is enough). `lookup` replaces the network; tests use it.
    """
    started = time.monotonic()
    try:
        name = normalize_host(spec.name)
    except ValueError:  # the monitor form does not let such names in
        return _failed(ErrorType.DNS, "invalid name")
    try:
        server = guarded_nameserver(spec.server, policy) if spec.server else None
        records = (lookup or resolve)(name, spec.record_type, server, spec.timeout_s)
    except FetchError as exc:
        return exc.outcome(started)
    except dns.exception.Timeout:
        detail = f"no DNS answer within {spec.timeout_s:g}s"
        return _failed(ErrorType.TIMEOUT, detail, elapsed_ms(started))
    except dns.exception.DNSException as exc:
        response_ms = elapsed_ms(started) if _was_answered(exc) else None
        return _failed(ErrorType.DNS, _failure_detail(exc, name), response_ms)
    response_ms = elapsed_ms(started)

    if not records:
        detail = f"{name} has no {spec.record_type} records"
        return _failed(ErrorType.DNS, detail, response_ms)
    if spec.expected and not _contains(records, spec.record_type, spec.expected):
        detail = f"expected {spec.expected}, got {', '.join(records)}"
        return _failed(ErrorType.DNS_MISMATCH, detail, response_ms)
    return CheckOutcome(ok=True, response_ms=response_ms)


def _failed(error_type: ErrorType, detail: str, response_ms: int | None = None) -> CheckOutcome:
    return CheckOutcome(
        ok=False,
        response_ms=response_ms,
        error_type=error_type,
        error_detail=truncate_detail(detail),  # records can be long
    )


def resolve(name: str, record_type: str, server: str | None, timeout_s: float) -> list[str]:
    """Ask the DNS server, or the system's DNS servers if `server` is None.

    Answers that point elsewhere (CNAME) are followed, as every resolver does: the records
    returned are those of the type that was asked for. They are sorted, MX records by their
    preference: servers rotate the order, and the detail of a failure should not change
    with it.
    """
    if server is None:
        resolver = dns.resolver.Resolver()  # /etc/resolv.conf, the registry on Windows
    else:
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = [server]
    resolver.use_edns(0, 0, EDNS_PAYLOAD)
    resolver.timeout = timeout_s
    resolver.lifetime = timeout_s
    answer = resolver.resolve(
        dns.name.from_text(name), record_type, search=False, raise_on_no_answer=False
    )
    return [record_text(record) for record in sorted(answer, key=_order)]


def _order(record: dns.rdata.Rdata) -> tuple[int, str]:
    if isinstance(record, dns.rdtypes.mxbase.MXBase):
        return record.preference, record_text(record)
    return 0, record_text(record)


def record_text(record: dns.rdata.Rdata) -> str:
    """One record as text, in the form of `normalize_answer`.

    Names are lower case and without the final dot, addresses in their short form. A TXT
    record is the text of its strings joined together, without quotes.
    """
    if isinstance(record, dns.rdtypes.IN.A.A | dns.rdtypes.IN.AAAA.AAAA):
        return str(ipaddress.ip_address(record.address))
    if isinstance(record, dns.rdtypes.nsbase.NSBase):  # CNAME and NS
        return _name_text(record.target)
    if isinstance(record, dns.rdtypes.mxbase.MXBase):
        return f"{record.preference} {_name_text(record.exchange)}"
    if isinstance(record, dns.rdtypes.txtbase.TXTBase):
        return b"".join(record.strings).decode("utf-8", errors="replace")
    return record.to_text()


def normalize_answer(record_type: str, text: str) -> str:
    """The form in which an expected answer is compared with the records.

    A and AAAA: an IP address. CNAME and NS: a host name. MX: a host name, with or without
    its preference ("10 mail.example.com"). TXT: any text; quotes around it are dropped.
    Raises ValueError if `text` cannot be a record of the type.
    """
    text = text.strip()
    if record_type == "A":
        return str(ipaddress.IPv4Address(text))
    if record_type == "AAAA":
        return str(ipaddress.IPv6Address(text))
    if record_type in ("CNAME", "NS"):
        return _host(text)
    if record_type == "MX":
        parts = text.split()
        if len(parts) == 1:
            return _host(parts[0])
        if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) <= 0xFFFF:
            return f"{int(parts[0])} {_host(parts[1])}"
        raise ValueError("not an MX record")
    if record_type == "TXT":
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        if not text:
            raise ValueError("empty text")
        return text
    raise ValueError(f"unknown record type {record_type}")


def _host(text: str) -> str:
    host = normalize_host(text)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError("an IP address instead of a host name")


def _name_text(name: dns.name.Name) -> str:
    return name.to_text(omit_final_dot=True).lower()


def _contains(records: Sequence[str], record_type: str, expected: str) -> bool:
    try:
        wanted = normalize_answer(record_type, expected)
    except ValueError:
        return False  # the monitor form does not let such a value in
    if record_type == "MX" and " " not in wanted:
        return any(record.partition(" ")[2] == wanted for record in records)
    return wanted in records


def _errors(exc: dns.exception.DNSException) -> list[dns.resolver.ErrorTuple]:
    """What each DNS server answered, for the exceptions that know it."""
    errors: list[dns.resolver.ErrorTuple] = exc.kwargs.get("errors") or []
    return errors


def _was_answered(exc: dns.exception.DNSException) -> bool:
    """Whether a DNS server answered at all, so that the time it took means something."""
    return isinstance(exc, dns.resolver.NXDOMAIN | dns.resolver.YXDOMAIN) or any(
        isinstance(error[3], str) for error in _errors(exc)
    )


def _failure_detail(exc: dns.exception.DNSException, name: str) -> str:
    """English text without a secret: the name and the DNS server come from the monitor."""
    if isinstance(exc, dns.resolver.NXDOMAIN):
        return f"{name} does not exist (NXDOMAIN)"
    if isinstance(exc, dns.resolver.NoResolverConfiguration):
        return "no DNS server is configured on this system"
    if isinstance(exc, dns.resolver.YXDOMAIN):
        return f"{name} is too long after DNAME substitution (YXDOMAIN)"
    for server, _tcp, _port, error, _response in _errors(exc):
        # "Do53:192.0.2.53@53" -> "192.0.2.53"
        address = (server or "").partition(":")[2].rpartition("@")[0] or "?"
        if isinstance(error, str):  # a response code such as SERVFAIL or REFUSED
            return f"the DNS server {address} answered {error}"
        if isinstance(error, OSError):
            return f"the DNS server {address} could not be reached: {socket_error_reason(error)}"
        return f"the DNS server {address} sent an invalid answer ({type(error).__name__})"
    return f"the lookup failed ({type(exc).__name__})"
