"""Input and output types of the check engine."""

from collections.abc import Mapping
from dataclasses import dataclass, field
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


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckSpec:
    """Everything needed to run one HTTP(S) check."""

    url: str
    user_agent: str
    method: str = "GET"
    headers: Mapping[str, str] = field(default_factory=dict)
    body: str = ""
    expected_status: int = 200
    keyword: str = ""
    timeout_s: float = 10.0


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckOutcome:
    """Result of one check. `error_detail` is short English text without secrets."""

    ok: bool
    status_code: int | None = None
    response_ms: int | None = None
    error_type: ErrorType | None = None
    error_detail: str = ""


def truncate_detail(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= MAX_DETAIL_LENGTH:
        return text
    return text[: MAX_DETAIL_LENGTH - 1] + "…"
