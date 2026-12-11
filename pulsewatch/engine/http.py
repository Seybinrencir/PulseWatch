"""HTTP(S) and keyword checks."""

import time

import httpx

from .netguard import FetchError, NetPolicy, Resolver, guarded_request
from .types import CheckOutcome, CheckSpec, ErrorType

# Headers the engine controls; user-supplied values for these are ignored.
_RESERVED_HEADERS = frozenset({"host", "content-length", "transfer-encoding", "accept-encoding"})
_METHODS_WITH_BODY = frozenset({"POST", "PUT", "PATCH"})


def run_http_check(
    spec: CheckSpec,
    policy: NetPolicy,
    *,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
) -> CheckOutcome:
    """Run one HTTP(S) check. Never raises for network problems: they become outcomes.

    The check passes when the final response (after redirects) has `expected_status`
    and, if `keyword` is set, the keyword occurs in the first 1 MB of the body
    (case-sensitive).
    """
    method = spec.method.upper()
    headers = httpx.Headers(
        {k: v for k, v in spec.headers.items() if k.lower() not in _RESERVED_HEADERS}
    )
    headers.setdefault("User-Agent", spec.user_agent)
    content = spec.body.encode() if spec.body and method in _METHODS_WITH_BODY else None

    started = time.monotonic()
    try:
        result = guarded_request(
            method,
            spec.url,
            policy=policy,
            timeout_s=spec.timeout_s,
            headers=headers,
            content=content,
            resolver=resolver,
            transport=transport,
        )
    except FetchError as exc:
        elapsed = round((time.monotonic() - started) * 1000)
        return CheckOutcome(
            ok=False,
            response_ms=elapsed if exc.error_type == ErrorType.TIMEOUT else None,
            error_type=exc.error_type,
            error_detail=exc.detail,
        )

    if result.status_code != spec.expected_status:
        return CheckOutcome(
            ok=False,
            status_code=result.status_code,
            response_ms=result.elapsed_ms,
            error_type=ErrorType.STATUS,
            error_detail=f"expected status {spec.expected_status}, got {result.status_code}",
        )

    if spec.keyword and spec.keyword not in result.text():
        scope = "the first 1 MB of the response" if result.truncated else "the response"
        return CheckOutcome(
            ok=False,
            status_code=result.status_code,
            response_ms=result.elapsed_ms,
            error_type=ErrorType.KEYWORD,
            error_detail=f"keyword not found in {scope}",
        )

    return CheckOutcome(ok=True, status_code=result.status_code, response_ms=result.elapsed_ms)
