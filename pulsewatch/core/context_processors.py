from typing import Any

from django.conf import settings
from django.http import HttpRequest

THEMES = ("light", "dark")


def pulsewatch(request: HttpRequest) -> dict[str, Any]:
    theme = request.COOKIES.get("theme")
    return {
        "PULSEWATCH_VERSION": settings.PULSEWATCH_VERSION,
        # Set by static/js/theme.js; anything else means "follow the system".
        "THEME": theme if theme in THEMES else "",
    }
