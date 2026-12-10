from typing import Any

from django.conf import settings
from django.http import HttpRequest


def pulsewatch(request: HttpRequest) -> dict[str, Any]:
    return {"PULSEWATCH_VERSION": settings.PULSEWATCH_VERSION}
