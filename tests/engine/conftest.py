"""Engine test helpers. Nothing here touches the network or Django.

- `dns` is a fake resolver: map hostnames to addresses with `dns.add(...)`.
- `router` is a respx router behind an httpx.MockTransport. Because netguard pins the
  connection to the resolved IP, routes are written against the IP, e.g.
  `router.get("https://93.184.216.34/")`, and the hostname shows up in the Host header.
- `respond(...)` builds a response whose body is streamed in chunks (respx's own
  responses are pre-read, which hides bugs in streaming code).
"""

from collections.abc import Iterator, Mapping

import httpx
import pytest
import respx

from pulsewatch.engine.netguard import FetchError
from pulsewatch.engine.types import ErrorType

PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_2 = "93.184.216.35"


class ChunkedStream(httpx.SyncByteStream):
    def __init__(self, data: bytes, chunk_size: int = 64 * 1024) -> None:
        self.data = data
        self.chunk_size = chunk_size

    def __iter__(self) -> Iterator[bytes]:
        for start in range(0, len(self.data), self.chunk_size):
            yield self.data[start : start + self.chunk_size]


def respond(
    status: int = 200,
    body: bytes | str = b"",
    headers: Mapping[str, str] | None = None,
    chunk_size: int = 64 * 1024,
):
    data = body.encode() if isinstance(body, str) else body

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status, headers=headers, stream=ChunkedStream(data, chunk_size), request=request
        )

    return handler


class FakeResolver:
    def __init__(self) -> None:
        self.records: dict[str, list[str]] = {}
        self.calls: list[tuple[str, int]] = []

    def add(self, host: str, *addresses: str) -> None:
        self.records[host] = list(addresses)

    def __call__(self, host: str, port: int, timeout_s: float) -> list[str]:
        self.calls.append((host, port))
        if host not in self.records:
            raise FetchError(ErrorType.DNS, f"DNS lookup for {host} failed: not found")
        return self.records[host]


@pytest.fixture
def dns() -> FakeResolver:
    resolver = FakeResolver()
    resolver.add("example.com", PUBLIC_IP)
    return resolver


@pytest.fixture
def router() -> respx.Router:
    return respx.Router(assert_all_called=False, assert_all_mocked=True)


@pytest.fixture
def transport(router: respx.Router) -> httpx.MockTransport:
    return httpx.MockTransport(router.handler)
