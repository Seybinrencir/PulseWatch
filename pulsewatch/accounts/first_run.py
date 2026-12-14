"""First-run wizard: the administrator's account, a first monitor and a notification channel.

It opens by itself while a PulseWatch has no user, because nobody could log in (see
views.LoginView). Whoever comes first gets the account, so the README asks to do this right
after the start. Only the first step is necessary.
"""

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from pulsewatch.monitors.forms import FirstMonitorForm
from pulsewatch.monitors.models import Monitor
from pulsewatch.notifications.models import NotificationChannel

from .forms import AdministratorForm
from .models import User


@sensitive_post_parameters()
@never_cache
@require_http_methods(["GET", "POST"])
def administrator(request: HttpRequest) -> HttpResponse:
    """Step 1. Closed for good as soon as there is a user."""
    if User.objects.exists():
        return redirect("home")
    form = AdministratorForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = _create_first_user(form)
        if user is None:
            return redirect("home")
        login(request, user)
        return redirect("setup_monitor")
    return render(request, "setup/administrator.html", {"form": form, "step": 1})


@transaction.atomic
def _create_first_user(form: AdministratorForm) -> User | None:
    """Save the user, or return None if another request was faster."""
    # There is no user row to lock yet, so lock the row that stands for the user table.
    ContentType.objects.select_for_update().get(app_label="accounts", model="user")
    return None if User.objects.exists() else form.save()


@login_required
@require_http_methods(["GET", "POST"])
def first_monitor(request: HttpRequest) -> HttpResponse:
    """Step 2."""
    if Monitor.objects.filter(owner_id=request.user.pk).exists():
        return redirect("setup_notifications")
    form = FirstMonitorForm(request.POST or None, owner=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        monitor = form.save()
        messages.success(request, _("Monitor “%(name)s” created.") % {"name": monitor.name})
        return redirect("setup_notifications")
    return render(request, "setup/monitor.html", {"form": form, "step": 2})


@login_required
@require_safe
def first_channel(request: HttpRequest) -> HttpResponse:
    """Step 3: leads to the form of the chosen channel."""
    if NotificationChannel.objects.filter(owner_id=request.user.pk).exists():
        return redirect("home")
    context = {"kinds": NotificationChannel.Kind.choices, "step": 3}
    return render(request, "setup/notifications.html", context)
