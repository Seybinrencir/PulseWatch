"""Django system checks. They run on `migrate` (the web container's start) and `check`."""

from typing import Any

from django.core.checks import CheckMessage, Error, register
from django.core.exceptions import ImproperlyConfigured

from .encryption import get_fernet


@register()
def fernet_key_check(app_configs: Any = None, **kwargs: Any) -> list[CheckMessage]:
    try:
        get_fernet()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="pulsewatch.E001")]
    return []
