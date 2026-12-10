from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_POST
from django.views.i18n import set_language as django_set_language

from .middleware import SUPPORTED_LANGUAGES


@require_POST
def set_language(request: HttpRequest) -> HttpResponse:
    """Switch the UI language: sets the cookie and, when logged in, saves the preference."""
    response = django_set_language(request)
    language = request.POST.get("language")
    user = request.user
    if language in SUPPORTED_LANGUAGES and user.is_authenticated:
        user.language = language  # type: ignore[union-attr]
        user.save(update_fields=["language"])  # type: ignore[union-attr]
    return response
