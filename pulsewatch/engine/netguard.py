"""Outbound request guard (SSRF protection), see AGENTS.md 5.3.

Every HTTP check and every outbound notification request goes through `guarded_request`,
every TCP and SSL check through `guarded_connect`, and the DNS server that a DNS check
names through `guarded_nameserver`. Never call httpx or open a socket directly for a
user-supplied target.

How a request is guarded:

1. Only `http` and `https` URLs are accepted.
2. The host is resolved once and *every* A/AAAA record is checked against the policy; one
   bad record blocks the request (no "pick the safe one" games).
3. The connection goes to the validated IP, while the Host header and TLS SNI keep the
   original hostname. The certificate is verified against that hostname. This stops DNS
   rebinding: the name is never resolved a second time by someone else.
4. Redirects are followed by hand (at most `MAX_REDIRECTS`); each hop repeats 1-3.
5. At most `MAX_BODY_BYTES` of the body are read, and the whole exchange is bounded by
   the timeout.

A plain connection is guarded by steps 2 and 3 alone: the caller gets a socket that is
connected to the validated IP. A DNS server must be given as an IP address, which is
checked as in step 2. The system's own DNS servers are not checked: every lookup above
uses them too.

Errors are raised as `FetchError` with an `ErrorType` code and a short English detail
that never contains the URL path or query (they can hold secrets such as bot tokens).
"""

from __future__ import annotations

import errno
import ipaddress
import os
import re
import socket
import ssl
import time
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

from .types import CheckOutcome, ErrorType, truncate_detail

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

#: (host, port, timeout_s) -> IP address strings. Raises `FetchError` on failure.
Resolver = Callable[[str, int, float], Sequence[str]]
#: (ip, port, timeout_s) -> connected TCP socket. Raises OSError on failure.
Connector = Callable[[IPAddress, int, float], socket.socket]

ALLOWED_SCHEMES = frozenset({"http", "https"})
MAX_REDIRECTS = 5
MAX_BODY_BYTES = 1024 * 1024
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

MAX_HOST_LENGTH = 253
# Underscores are not valid in host names, but internal names (Docker services) have them.
_HOST_LABEL = re.compile(r"(?!-)[a-z0-9_-]{1,63}(?<!-)")

# Cloud metadata endpoints. 169.254.169.254 is link-local anyway; the others sit inside
# ranges that an admin might allow, so they are listed explicitly and never allowed.
_METADATA_IPS: frozenset[IPAddress] = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "169.254.169.254",  # AWS, GCP, Azure, DigitalOcean, ...
        "fd00:ec2::254",  # AWS IPv6
        "100.100.100.200",  # Alibaba Cloud
    )
)

# Blocked by default, allowed by PULSEWATCH_ALLOW_PRIVATE_TARGETS or the CIDR allowlist.
# 100.64.0.0/10 (carrier-grade NAT, also used by Tailscale) is treated as private.
_PRIVATE_NETWORKS: tuple[IPNetwork, ...] = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
)

_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")

# Headers that must not follow a redirect to another origin.
_CREDENTIAL_HEADERS = ("authorization", "proxy-authorization", "cookie")


class FetchError(Exception):
    """A guarded request failed. `detail` is safe to store and show."""

    def __init__(self, error_type: ErrorType, detail: str) -> None:
        self.error_type = error_type
        self.detail = truncate_detail(detail)
        super().__init__(self.detail)

    def outcome(self, started: float) -> CheckOutcome:
        """The failed check this error means; `started` is its `time.monotonic()` start."""
        return CheckOutcome(
            ok=False,
            response_ms=elapsed_ms(started) if self.error_type == ErrorType.TIMEOUT else None,
            error_type=self.error_type,
            error_detail=self.detail,
        )


def elapsed_ms(started: float) -> int:
    """Milliseconds since `started`, a `time.monotonic()` value."""
    return round((time.monotonic() - started) * 1000)


# --- Policy -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NetPolicy:
    """Which targets outbound requests may reach."""

    allow_private: bool = False
    allowlist: tuple[IPNetwork, ...] = ()

    def is_allowlisted(self, ip: IPAddress) -> bool:
        return any(ip in network for network in self.allowlist)


def parse_allowlist(value: str | Iterable[str]) -> tuple[IPNetwork, ...]:
    """Parse "10.0.0.0/8, 192.168.1.5" (or an iterable of entries) into networks.

    Raises ValueError on an invalid entry.
    """
    items = value.replace(",", " ").split() if isinstance(value, str) else value
    return tuple(ipaddress.ip_network(item.strip(), strict=False) for item in items if item)


def ip_block_reason(ip: IPAddress, policy: NetPolicy) -> str | None:
    """Return why `ip` may not be contacted, or None if it is allowed."""
    for candidate in _embedded_addresses(ip):
        reason = _single_block_reason(candidate, policy)
        if reason is not None:
            return reason
    return None


def _embedded_addresses(ip: IPAddress) -> list[IPAddress]:
    """The address itself plus any IPv4 address tunnelled inside it.

    IPv4-mapped (::ffff:a.b.c.d) is replaced by its IPv4 address; NAT64 and 6to4 forms
    are checked alongside it, so ::ffff:127.0.0.1 or 64:ff9b::7f00:1 cannot reach
    localhost.
    """
    if isinstance(ip, ipaddress.IPv4Address):
        return [ip]
    if ip.scope_id is not None:
        # A zone ("fd00:ec2::254%1") would make the address differ from the listed ones.
        ip = ipaddress.IPv6Address(int(ip))
    if ip.ipv4_mapped is not None:
        return [ip.ipv4_mapped]
    # Embedded IPv4 first, so the reported reason names what the address really reaches.
    candidates: list[IPAddress] = []
    if ip in _NAT64_PREFIX:
        candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if ip.sixtofour is not None:
        candidates.append(ip.sixtofour)
    candidates.append(ip)
    return candidates


def _single_block_reason(ip: IPAddress, policy: NetPolicy) -> str | None:
    # Always blocked, whatever the settings say.
    if ip in _METADATA_IPS:
        return "cloud metadata"
    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link-local"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_multicast:
        return "multicast"
    # Private networks: blocked unless the admin opted in.
    if any(ip in network for network in _PRIVATE_NETWORKS):
        if policy.allow_private or policy.is_allowlisted(ip):
            return None
        return "private network"
    # Anything else that is not public internet (reserved, documentation, benchmarking,
    # broadcast ...): blocked unless explicitly allowlisted.
    if not ip.is_global:
        return None if policy.is_allowlisted(ip) else "reserved"
    return None


# --- DNS ----------------------------------------------------------------------------

_dns_pool: ThreadPoolExecutor | None = None
_dns_pool_pid: int | None = None


def _get_dns_pool() -> ThreadPoolExecutor:
    # getaddrinfo() has no timeout, so it runs in a worker thread we can stop waiting
    # for. The pool is per process: Celery's prefork workers must not inherit it.
    global _dns_pool, _dns_pool_pid
    if _dns_pool is None or _dns_pool_pid != os.getpid():
        _dns_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="netguard-dns")
        _dns_pool_pid = os.getpid()
    return _dns_pool


def system_resolver(host: str, port: int, timeout_s: float) -> list[str]:
    """Resolve `host` with the system resolver, bounded by `timeout_s`."""
    future = _get_dns_pool().submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    try:
        infos = future.result(timeout=max(timeout_s, 0.001))
    except TimeoutError:
        raise FetchError(ErrorType.TIMEOUT, f"DNS lookup for {host} timed out") from None
    except (OSError, UnicodeError) as exc:
        reason = getattr(exc, "strerror", None) or ""
        if not reason or not reason.isascii():  # localized OS text: keep details English
            reason = exc.__class__.__name__
        raise FetchError(ErrorType.DNS, f"DNS lookup for {host} failed: {reason}") from None

    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]  # drop an IPv6 zone id
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise FetchError(ErrorType.DNS, f"{host} has no A or AAAA records")
    return addresses


# --- Targets ------------------------------------------------------------------------


def normalize_host(host: str) -> str:
    """The form DNS and TLS need: lower case, IDNA-encoded, no brackets or trailing dot.

    Raises ValueError unless `host` is a plain host name or IP address: no URL, no port.
    """
    try:
        name = httpx.URL(scheme="https", host=host).raw_host.decode("ascii")
    except httpx.InvalidURL:
        name = ""
    if _is_ip_literal(name):
        return name
    name = name.removesuffix(".")
    if len(name) > MAX_HOST_LENGTH or not all(map(_HOST_LABEL.fullmatch, name.split("."))):
        raise ValueError("not a host name or IP address")
    return name


def _allowed_addresses(
    host: str, port: int, *, policy: NetPolicy, resolver: Resolver | None, timeout_s: float
) -> list[IPAddress]:
    """Every address of `host`, in the resolver's order.

    Raises FetchError unless the policy allows all of them: one bad address blocks the host.
    """
    addresses: list[IPAddress] = []
    if _is_ip_literal(host):
        addresses.append(ipaddress.ip_address(host))
    else:
        for raw in (resolver or system_resolver)(host, port, timeout_s):
            try:
                addresses.append(ipaddress.ip_address(raw))
            except ValueError:
                raise FetchError(ErrorType.DNS, f"{host} resolved to an invalid address") from None
    if not addresses:
        raise FetchError(ErrorType.DNS, f"{host} has no A or AAAA records")
    for ip in addresses:
        reason = ip_block_reason(ip, policy)
        if reason is not None:
            raise FetchError(
                ErrorType.BLOCKED, f"{host} -> {ip} is not an allowed target ({reason})"
            )
    return addresses


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# --- Plain connection ---------------------------------------------------------------


def guarded_connect(
    host: str,
    port: int,
    *,
    policy: NetPolicy,
    timeout_s: float,
    resolver: Resolver | None = None,
    connector: Connector | None = None,
) -> socket.socket:
    """Open a TCP connection to a validated address of `host` and return the socket.

    Addresses are tried in order until one accepts; all of it is bounded by the timeout.
    `connector` replaces the network; tests use it.
    """
    deadline = time.monotonic() + timeout_s
    try:
        host = normalize_host(host)
    except ValueError as exc:
        raise FetchError(ErrorType.BLOCKED, f"invalid host: {exc}") from None
    addresses = _allowed_addresses(
        host, port, policy=policy, resolver=resolver, timeout_s=timeout_s
    )
    connect = connector or _open_socket
    failure = ""
    for ip in addresses:
        try:
            return connect(ip, port, remaining_time(deadline))
        except TimeoutError:
            raise FetchError(
                ErrorType.TIMEOUT, f"could not connect within {timeout_s:g}s"
            ) from None
        except OSError as exc:
            failure = socket_error_reason(exc)  # try the next address
    raise FetchError(ErrorType.REFUSED, f"connection failed: {failure}")


def _open_socket(ip: IPAddress, port: int, timeout_s: float) -> socket.socket:
    # An IP address, never a name: nothing is resolved a second time here.
    return socket.create_connection((str(ip), port), timeout=timeout_s)


# --- DNS server ---------------------------------------------------------------------


def guarded_nameserver(address: str, policy: NetPolicy) -> str:
    """The DNS server that a DNS check asks, as a normalized IP address.

    Only an IP address is accepted: a host name would need a lookup of its own, and
    dnspython would take a URL for DNS over HTTPS, which no policy check would see.
    Raises FetchError (`blocked`) unless the policy allows the address.
    """
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        raise FetchError(ErrorType.BLOCKED, "the DNS server must be an IP address") from None
    reason = ip_block_reason(ip, policy)
    if reason is not None:
        raise FetchError(ErrorType.BLOCKED, f"DNS server {ip} is not an allowed target ({reason})")
    return str(ip)


# --- Transport ----------------------------------------------------------------------


class GuardedTransport(httpx.BaseTransport):
    """httpx transport that validates the target and pins the connection to its IP."""

    def __init__(
        self,
        policy: NetPolicy,
        *,
        resolver: Resolver | None = None,
        inner: httpx.BaseTransport | None = None,
    ) -> None:
        self._policy = policy
        self._resolver = resolver
        # No keep-alive: a pooled connection is keyed by IP, so reusing it for another
        # hostname on the same IP would skip that hostname's certificate check.
        self._inner = inner or httpx.HTTPTransport(
            limits=httpx.Limits(max_keepalive_connections=0), retries=0
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.scheme not in ALLOWED_SCHEMES:
            raise FetchError(ErrorType.BLOCKED, f"URL scheme '{url.scheme}' is not allowed")
        host = url.raw_host.decode("ascii").lower()
        if not host:
            raise FetchError(ErrorType.BLOCKED, "URL has no host")

        timeouts = request.extensions.get("timeout") or {}
        addresses = _allowed_addresses(
            host,
            url.port or (443 if url.scheme == "https" else 80),
            policy=self._policy,
            resolver=self._resolver,
            timeout_s=timeouts.get("connect") or 10.0,
        )

        extensions = dict(request.extensions)
        if url.scheme == "https" and not _is_ip_literal(host):
            extensions["sni_hostname"] = host

        last_error: httpx.ConnectError | None = None
        for ip in addresses:
            pinned = httpx.Request(
                request.method,
                url.copy_with(host=str(ip)),
                headers=request.headers,  # keeps the original Host header
                stream=request.stream,
                extensions=extensions,
            )
            try:
                return self._inner.handle_request(pinned)
            except httpx.ConnectError as exc:
                if _find_ssl_error(exc) is not None:
                    raise
                last_error = exc  # try the next address
        if last_error is None:  # pragma: no cover - addresses is never empty
            raise FetchError(ErrorType.DNS, f"{host} has no usable address")
        raise last_error

    def close(self) -> None:
        self._inner.close()


# --- Request ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FetchResult:
    status_code: int
    headers: httpx.Headers
    body: bytes  # decoded body, at most MAX_BODY_BYTES
    truncated: bool
    charset: str | None
    redirects: int
    elapsed_ms: int

    def text(self) -> str:
        try:
            return self.body.decode(self.charset or "utf-8", errors="replace")
        except LookupError:  # unknown charset in Content-Type
            return self.body.decode("utf-8", errors="replace")


def guarded_request(
    method: str,
    url: str,
    *,
    policy: NetPolicy,
    timeout_s: float,
    headers: Mapping[str, str] | None = None,
    content: bytes | None = None,
    max_redirects: int = MAX_REDIRECTS,
    max_body_bytes: int = MAX_BODY_BYTES,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
) -> FetchResult:
    """Send one request through netguard and return the (redirect-followed) response.

    With `max_redirects=0` a redirect is not an error: it is returned as the response, so
    a caller that must not be redirected (signed webhooks) can report it.
    `transport` replaces the network layer below the guard; tests use it.
    """
    started = time.monotonic()
    deadline = started + timeout_s
    request_headers = httpx.Headers(headers)
    # Ask for an uncompressed body: the size cap then applies to what the server sends.
    request_headers["Accept-Encoding"] = "identity"
    current_url = httpx.URL(url)
    current_method = method.upper()
    current_content = content
    guard = GuardedTransport(policy, resolver=resolver, inner=transport)

    try:
        with httpx.Client(transport=guard, follow_redirects=False, trust_env=False) as client:
            for redirects in range(max_redirects + 1):
                remaining = remaining_time(deadline)
                with client.stream(
                    current_method,
                    current_url,
                    headers=request_headers,
                    content=current_content,
                    timeout=httpx.Timeout(remaining),
                ) as response:
                    location = response.headers.get("location")
                    if max_redirects and response.status_code in REDIRECT_STATUSES and location:
                        next_url = current_url.join(location)
                        if _origin(next_url) != _origin(current_url):
                            for name in _CREDENTIAL_HEADERS:
                                request_headers.pop(name, None)
                        if response.status_code == 303 or (
                            response.status_code in (301, 302) and current_method == "POST"
                        ):
                            current_method = "GET" if current_method != "HEAD" else "HEAD"
                            current_content = None
                        current_url = next_url
                        continue

                    body, truncated = _read_body(response, max_body_bytes, deadline)
                    return FetchResult(
                        status_code=response.status_code,
                        headers=response.headers,
                        body=body,
                        truncated=truncated,
                        charset=response.charset_encoding,
                        redirects=redirects,
                        elapsed_ms=elapsed_ms(started),
                    )
            raise FetchError(ErrorType.STATUS, f"too many redirects (more than {max_redirects})")
    except FetchError:
        raise
    except httpx.TimeoutException as exc:
        raise FetchError(ErrorType.TIMEOUT, _timeout_detail(exc, timeout_s)) from None
    except httpx.ConnectError as exc:
        ssl_error = _find_ssl_error(exc)
        if ssl_error is not None:
            raise FetchError(ErrorType.TLS, tls_error_detail(ssl_error)) from None
        raise FetchError(
            ErrorType.REFUSED, f"connection failed: {socket_error_reason(exc)}"
        ) from None
    except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
        raise FetchError(ErrorType.BLOCKED, f"invalid URL: {_short(exc)}") from None
    except httpx.HTTPError as exc:
        # Connection reset, broken protocol, ... after the connection was made.
        raise FetchError(
            ErrorType.REFUSED, f"connection error: {socket_error_reason(exc)}"
        ) from None


def remaining_time(deadline: float) -> float:
    """Seconds until `deadline` (a `time.monotonic()` value); FetchError once it has passed."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise FetchError(ErrorType.TIMEOUT, "timed out")
    return remaining


def _origin(url: httpx.URL) -> tuple[str, bytes, int | None]:
    return url.scheme, url.raw_host, url.port


def _read_body(response: httpx.Response, limit: int, deadline: float) -> tuple[bytes, bool]:
    raw = bytearray()
    truncated = False
    for chunk in response.iter_raw():
        raw.extend(chunk)
        if len(raw) > limit:
            # Only cut once we have seen data past the limit, so a body of exactly
            # `limit` bytes is not reported as truncated.
            truncated = True
            del raw[limit:]
            break
        if time.monotonic() > deadline:
            raise FetchError(ErrorType.TIMEOUT, "timed out while reading the response body")
    body, decoded_truncated = _decode_body(bytes(raw), response.headers, limit)
    return body, truncated or decoded_truncated


def _decode_body(raw: bytes, headers: httpx.Headers, limit: int) -> tuple[bytes, bool]:
    """Undo gzip/deflate if the server ignored Accept-Encoding: identity.

    Output is capped at `limit` so a small compressed body cannot expand without bound.
    Unknown encodings (br, zstd) are returned as-is.
    """
    encoding = headers.get("content-encoding", "").strip().lower()
    if encoding in ("gzip", "x-gzip"):
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decompressor = zlib.decompressobj()
    else:
        return raw, False
    try:
        body = decompressor.decompress(raw, limit)
    except zlib.error:
        return raw, False
    return body, bool(decompressor.unconsumed_tail)


def _find_ssl_error(exc: BaseException) -> ssl.SSLError | ssl.CertificateError | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError | ssl.CertificateError):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def tls_error_detail(error: ssl.SSLError | ssl.CertificateError) -> str:
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"certificate verification failed: {error.verify_message or _short(error)}"
    reason = getattr(error, "reason", None)
    return f"TLS handshake failed: {reason or _short(error)}"


def _timeout_detail(exc: httpx.TimeoutException, timeout_s: float) -> str:
    if isinstance(exc, httpx.ConnectTimeout):
        return f"could not connect within {timeout_s:g}s"
    return f"no complete response within {timeout_s:g}s"


# OS error messages are localized (Windows) and differ per platform; details must be
# stable English, so common socket errors get fixed wording. Windows codes included.
_SOCKET_ERRORS: dict[int, str] = {
    errno.ECONNREFUSED: "connection refused",
    errno.ECONNRESET: "connection reset by peer",
    errno.ECONNABORTED: "connection aborted",
    errno.EHOSTUNREACH: "host unreachable",
    errno.ENETUNREACH: "network unreachable",
    errno.ETIMEDOUT: "connection timed out",
    errno.EPIPE: "connection closed by peer",
    10061: "connection refused",  # WSAECONNREFUSED
    10054: "connection reset by peer",  # WSAECONNRESET
    10053: "connection aborted",  # WSAECONNABORTED
    10065: "host unreachable",  # WSAEHOSTUNREACH
    10051: "network unreachable",  # WSAENETUNREACH
    10060: "connection timed out",  # WSAETIMEDOUT
}


def socket_error_reason(exc: BaseException) -> str:
    """English reason for a connection-level failure."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, OSError):
            code = getattr(current, "winerror", None) or current.errno
            if code in _SOCKET_ERRORS:
                return _SOCKET_ERRORS[code]
            if code:
                return f"socket error {code}"
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    message = str(exc)
    if message.isascii():
        return message or exc.__class__.__name__
    return exc.__class__.__name__


def _short(exc: BaseException) -> str:
    """A one-line description of `exc` (socket-level messages carry no URL)."""
    return str(exc) or exc.__class__.__name__
