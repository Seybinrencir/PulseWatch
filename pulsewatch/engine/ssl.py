"""SSL certificate checks: is the certificate valid, and for how much longer?"""

import socket
import ssl
import time
from datetime import UTC, datetime, timedelta

import httpx

from .netguard import (
    Connector,
    FetchError,
    NetPolicy,
    Resolver,
    elapsed_ms,
    guarded_connect,
    normalize_host,
    remaining_time,
    socket_error_reason,
    tls_error_detail,
)
from .types import CheckOutcome, ErrorType, SslCheckSpec

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Private CAs may write 9999-12-31 for "never"; converted to a local time, that overflows.
_LATEST_EXPIRY = datetime(9999, 1, 1, tzinfo=UTC)


def run_ssl_check(
    spec: SslCheckSpec,
    policy: NetPolicy,
    *,
    resolver: Resolver | None = None,
    connector: Connector | None = None,
    context: ssl.SSLContext | None = None,
) -> CheckOutcome:
    """Run one certificate check. Never raises for network problems: they become outcomes.

    The check passes when the TLS handshake succeeds with a trusted certificate for the
    host that is valid for at least `cert_expiry_days` more days. A certificate that has
    already expired fails the handshake (`tls`), one that soon will is `cert_expiring`.
    `context` replaces the trusted certificate authorities; tests use it.
    """
    # What HTTP checks trust: certifi's list, or SSL_CERT_FILE / SSL_CERT_DIR.
    context = context or httpx.create_ssl_context()
    started = time.monotonic()
    deadline = started + spec.timeout_s
    try:
        connection = guarded_connect(
            spec.host,
            spec.port,
            policy=policy,
            timeout_s=spec.timeout_s,
            resolver=resolver,
            connector=connector,
        )
        with connection:
            connection.settimeout(remaining_time(deadline))
            expires_at = _certificate_expiry(connection, normalize_host(spec.host), context)
    except FetchError as exc:
        return exc.outcome(started)
    response_ms = elapsed_ms(started)

    left = expires_at - datetime.now(UTC)
    if left < timedelta(days=spec.cert_expiry_days):
        return CheckOutcome(
            ok=False,
            response_ms=response_ms,
            error_type=ErrorType.CERT_EXPIRING,
            error_detail=f"expires {_in_days(left)}, on {expires_at:%Y-%m-%d}",
            cert_expires_at=expires_at,
        )
    return CheckOutcome(ok=True, response_ms=response_ms, cert_expires_at=expires_at)


def _certificate_expiry(connection: socket.socket, host: str, context: ssl.SSLContext) -> datetime:
    """Do the TLS handshake and return when the verified certificate expires.

    The socket's timeout bounds the handshake as a whole, not each read.
    """
    try:
        with context.wrap_socket(connection, server_hostname=host) as tls:
            certificate = tls.getpeercert() or {}
    except TimeoutError:
        raise FetchError(ErrorType.TIMEOUT, "the TLS handshake timed out") from None
    except ssl.SSLError as exc:
        raise FetchError(ErrorType.TLS, tls_error_detail(exc)) from None
    except OSError as exc:
        raise FetchError(
            ErrorType.REFUSED, f"connection error: {socket_error_reason(exc)}"
        ) from None
    not_after = ssl.cert_time_to_seconds(str(certificate["notAfter"]))
    return min(_EPOCH + timedelta(seconds=not_after), _LATEST_EXPIRY)


def _in_days(left: timedelta) -> str:
    if left < timedelta(days=1):
        return "in less than a day"
    return "in 1 day" if left.days == 1 else f"in {left.days} days"
