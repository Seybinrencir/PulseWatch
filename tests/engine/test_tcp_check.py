"""run_tcp_check: an open port passes, everything else is a classified failure."""

import errno
import socket

import pytest

from pulsewatch.engine.netguard import NetPolicy
from pulsewatch.engine.tcp import run_tcp_check
from pulsewatch.engine.types import ErrorType, TcpCheckSpec


def check(dns, connector, **spec_fields):
    spec = TcpCheckSpec(**{"host": "example.com", "port": 5432, **spec_fields})
    return run_tcp_check(spec, NetPolicy(), resolver=dns, connector=connector)


def test_open_port(dns):
    ours, theirs = socket.socketpair()

    outcome = check(dns, lambda ip, port, timeout_s: ours)

    assert outcome.ok is True
    assert outcome.response_ms is not None
    assert outcome.status_code is None
    assert outcome.error_type is None
    with theirs:
        assert theirs.recv(1) == b""  # closed, without a byte sent


@pytest.mark.parametrize(
    ("failure", "error_type", "has_response_time"),
    [
        (ConnectionRefusedError(errno.ECONNREFUSED, "x"), ErrorType.REFUSED, False),
        (TimeoutError("timed out"), ErrorType.TIMEOUT, True),
    ],
)
def test_closed_port(dns, failure, error_type, has_response_time):
    def fail(ip, port, timeout_s):
        raise failure

    outcome = check(dns, fail)

    assert outcome.ok is False
    assert outcome.error_type == error_type
    assert outcome.error_detail
    assert (outcome.response_ms is not None) is has_response_time


def test_blocked_target(dns):
    outcome = check(dns, None, host="127.0.0.1")

    assert outcome.ok is False
    assert outcome.error_type == ErrorType.BLOCKED
