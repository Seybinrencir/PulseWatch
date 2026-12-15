import logging
from typing import Any

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest
from django.http.response import HttpResponse, HttpResponseBase
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST
from django.views.i18n import set_language as django_set_language

from . import tokens
from .forms import ApiTokenForm, LoginForm, OwnPasswordForm
from .middleware import SUPPORTED_LANGUAGES
from .models import ApiToken, User

logger = logging.getLogger(__name__)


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
    return _account_page(request, password_form=form)


def _account_page(
    request: HttpRequest,
    *,
    password_form: OwnPasswordForm | None = None,
    token_form: ApiTokenForm | None = None,
) -> HttpResponse:
    user: User = request.user  # type: ignore[assignment]
    context = {
        "form": password_form or OwnPasswordForm(user),
        "token_form": token_form or ApiTokenForm(),
        "tokens": user.api_tokens.all(),  # type: ignore[attr-defined]
    }
    return render(request, "users/account.html", context)


@never_cache
@login_required
@require_POST
def token_create(request: HttpRequest) -> HttpResponse:
    """A new API token for the user's own programs, shown once."""
    form = ApiTokenForm(request.POST)
    if not form.is_valid():
        return _account_page(request, token_form=form)
    created, value = tokens.create_token(request.user, form.cleaned_data["name"])  # type: ignore[arg-type]
    logger.info("API token %s added by user %s", created.pk, request.user.pk)
    # Shown in the answer to the POST, because only its hash is stored.
    context = {
        "token": created,
        "value": value,
        "api_url": request.build_absolute_uri(reverse("api:root")),
    }
    return render(request, "users/api_token.html", context)


@login_required
@require_POST
def token_delete(request: HttpRequest, pk: int) -> HttpResponse:
    token = get_object_or_404(ApiToken, pk=pk, user=request.user)
    token.delete()
    logger.info("API token %s deleted by user %s", pk, request.user.pk)
    messages.success(request, _("API token “%(name)s” deleted.") % {"name": token.name})
    return redirect("account")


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
