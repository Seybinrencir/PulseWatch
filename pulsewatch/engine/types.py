"""Input and output types of the check engine."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

MAX_DETAIL_LENGTH = 300


class ErrorType(StrEnum):
    """Why a check failed. Stored as-is; the UI translates these codes."""

    TIMEOUT = "timeout"
    DNS = "dns"
    TLS = "tls"
    REFUSED = "refused"
    STATUS = "status"
    KEYWORD = "keyword"
    BLOCKED = "blocked"
    CERT_EXPIRING = "cert_expiring"
    DNS_MISMATCH = "dns_mismatch"


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckSpec:
    """What every check needs; each type of check adds its own fields."""

    timeout_s: float = 10.0


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpCheckSpec(CheckSpec):
    """Everything needed to run one HTTP(S) or keyword check."""

    url: str
    user_agent: str
    method: str = "GET"
    headers: Mapping[str, str] = field(default_factory=dict)
    body: str = ""
    expected_status: int = 200
    keyword: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class TcpCheckSpec(CheckSpec):
    """Everything needed to run one TCP check."""

    host: str
    port: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SslCheckSpec(CheckSpec):
    """Everything needed to run one SSL certificate check."""

    host: str
    port: int
    cert_expiry_days: int  # fail when the certificate is valid for less than this


@dataclass(frozen=True, slots=True, kw_only=True)
class DnsCheckSpec(CheckSpec):
    """Everything needed to run one DNS record check."""

    name: str  # the domain name to look up
    record_type: str = "A"  # one of dns.RECORD_TYPES
    server: str = ""  # IP address of the DNS server to ask; empty: the system's servers
    expected: str = ""  # fail unless one of the records is this value


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckOutcome:
    """Result of one check. `error_detail` is short English text without secrets."""

    ok: bool
    status_code: int | None = None
    response_ms: int | None = None
    error_type: ErrorType | None = None
    error_detail: str = ""
    cert_expires_at: datetime | None = None  # SSL checks that saw a trusted certificate


def truncate_detail(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= MAX_DETAIL_LENGTH:
        return text
    return text[: MAX_DETAIL_LENGTH - 1] + "…"
