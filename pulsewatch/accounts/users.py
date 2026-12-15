"""The screens on which administrators manage the users."""

import logging

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import services
from .forms import UserForm
from .models import User
from .permissions import admin_required

logger = logging.getLogger(__name__)


def _lock(request: HttpRequest, pk: int) -> tuple[User, User]:
    """The administrator who sent the request and the user to change, both rows locked.

    Nobody can delete or lock out themselves or change their own role, and whoever does that
    to somebody else must be an administrator at that moment. So there is always one left,
    even if two administrators remove each other at the same time: the second request waits
    for the first one and is then refused.
    """
    rows = User.objects.select_for_update().filter(pk__in={request.user.pk, pk}).order_by("pk")
    users = list(rows)
    administrator = next((user for user in users if user == request.user), None)
    if not (administrator and administrator.is_active and administrator.can_manage_users):
        raise PermissionDenied
    target = next((user for user in users if user.pk == pk), None)
    if target is None:
        raise Http404
    return administrator, target


@admin_required
@require_safe
def user_list(request: HttpRequest) -> HttpResponse:
    return render(request, "users/list.html", {"users": User.objects.order_by("username")})


@admin_required
@never_cache
@require_http_methods(["GET", "POST"])
def user_create(request: HttpRequest) -> HttpResponse:
    form = UserForm(request.POST or None, administrator=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.language = get_language() or settings.LANGUAGE_CODE  # the administrator's
        password = services.set_temporary_password(user)
        logger.info("User %s (%s) added by user %s", user.pk, user.role, request.user.pk)
        return _show_password(request, user, password)
    return render(request, "users/form.html", {"form": form, "edited_user": None})


@admin_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def user_edit(request: HttpRequest, pk: int) -> HttpResponse:
    administrator, user = _lock(request, pk)
    form = UserForm(request.POST or None, instance=user, administrator=administrator)
    if request.method == "POST" and form.is_valid():
        form.save()
        if not user.is_active:
            services.end_sessions(user)
        logger.info(
            "User %s changed by user %s: role=%s is_active=%s",
            user.pk,
            administrator.pk,
            user.role,
            user.is_active,
        )
        messages.success(request, _("User “%(name)s” saved.") % {"name": user.username})
        return redirect("users:list")
    context = {"form": form, "edited_user": user, "is_self": user == administrator}
    return render(request, "users/form.html", context)


@admin_required
@never_cache
@require_POST
@transaction.atomic
def user_password(request: HttpRequest, pk: int) -> HttpResponse:
    """For a forgotten password: give the user a temporary one."""
    administrator, user = _lock(request, pk)
    if user == administrator:
        return redirect("account")
    password = services.set_temporary_password(user)
    logger.info("User %s got a temporary password from user %s", user.pk, administrator.pk)
    return _show_password(request, user, password)


def _show_password(request: HttpRequest, user: User, password: str) -> HttpResponse:
    # Shown in the answer to the POST, because the password is stored nowhere.
    context = {"edited_user": user, "password": password}
    return render(request, "users/temporary_password.html", context)


@admin_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def user_delete(request: HttpRequest, pk: int) -> HttpResponse:
    administrator, user = _lock(request, pk)
    if user == administrator:
        raise PermissionDenied
    if request.method == "POST":
        name = user.username
        services.delete_user(user, new_owner=administrator)
        logger.info("User %s deleted by user %s", pk, administrator.pk)
        messages.success(request, _("User “%(name)s” deleted.") % {"name": name})
        return redirect("users:list")
    return render(request, "users/confirm_delete.html", {"edited_user": user})
