"""The outbound request policy built from settings (AGENTS.md 5.3)."""

from django.conf import settings

from pulsewatch.engine.netguard import NetPolicy


def net_policy() -> NetPolicy:
    """Used by every check and every outbound notification request."""
    return NetPolicy(
        allow_private=settings.PULSEWATCH_ALLOW_PRIVATE_TARGETS,
        allowlist=settings.PULSEWATCH_TARGET_ALLOWLIST,
    )
