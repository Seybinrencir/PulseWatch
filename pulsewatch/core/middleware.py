from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse

# Everything comes from our own static files: no inline scripts or styles, no eval, no
# other hosts. htmx is configured to match in templates/base.html.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
    )
)


class ContentSecurityPolicyMiddleware:
    """Send a strict Content-Security-Policy with every response (AGENTS.md 5.6)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        # Django's debug error pages are built from inline styles and scripts.
        if not (settings.DEBUG and response.status_code >= 400):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response


class HtmxReloadMiddleware:
    """Let the browser load the whole page again when an HTMX request is turned away.

    This happens to an open page whose session has ended or whose user may do less than
    before. Otherwise the login page would appear inside the open page, and a refused click
    would do nothing.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        is_redirect = 300 <= response.status_code < 400
        if request.headers.get("HX-Request") == "true" and (
            is_redirect or response.status_code == 403
        ):
            response.headers["HX-Refresh"] = "true"
            if is_redirect:
                response.status_code = 204  # browsers follow a redirect before htmx sees it
        return response
