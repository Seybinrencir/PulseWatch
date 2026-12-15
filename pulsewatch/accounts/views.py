from typing import Any

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest
from django.http.response import HttpResponse, HttpResponseBase
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST
from django.views.i18n import set_language as django_set_language

from .forms import LoginForm, OwnPasswordForm
from .middleware import SUPPORTED_LANGUAGES
from .models import User


class LoginView(auth_views.LoginView):
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not User.objects.exists():
            return redirect("setup")  # the first-run wizard
        return super().dispatch(request, *args, **kwargs)


@sensitive_post_parameters()
@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def account(request: HttpRequest) -> HttpResponse:
    """The user's own role, language and password.

    With a temporary password it only asks for a new one, see TemporaryPasswordMiddleware.
    """
    user: User = request.user  # type: ignore[assignment]
    next_page = "home" if user.must_change_password else "account"
    form = OwnPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        update_session_auth_hash(request, user)  # this session goes on, all others end
        messages.success(request, _("Your password has been changed."))
        return redirect(next_page)
    return render(request, "users/account.html", {"form": form})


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
