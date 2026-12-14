"""TCP port checks."""

import time

from .netguard import Connector, FetchError, NetPolicy, Resolver, elapsed_ms, guarded_connect
from .types import CheckOutcome, TcpCheckSpec


def run_tcp_check(
    spec: TcpCheckSpec,
    policy: NetPolicy,
    *,
    resolver: Resolver | None = None,
    connector: Connector | None = None,
) -> CheckOutcome:
    """Run one TCP check. Never raises for network problems: they become outcomes.

    The check passes when the port accepts a connection. Nothing is sent, and the
    connection is closed right away.
    """
    started = time.monotonic()
    try:
        connection = guarded_connect(
            spec.host,
            spec.port,
            policy=policy,
            timeout_s=spec.timeout_s,
            resolver=resolver,
            connector=connector,
        )
    except FetchError as exc:
        return exc.outcome(started)
    response_ms = elapsed_ms(started)
    connection.close()
    return CheckOutcome(ok=True, response_ms=response_ms)
