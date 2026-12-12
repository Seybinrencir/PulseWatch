"""Notification channel screens, scoped to the logged-in user like the monitor screens."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from . import outbox
from .channels import SendError
from .forms import CHANNEL_FORMS
from .models import NotificationChannel, NotificationDelivery

RECENT_DELIVERIES = 20


def _owned(request: HttpRequest, pk: int) -> NotificationChannel:
    # `config` is decrypted only where it is needed.
    channels = NotificationChannel.objects.defer("config")
    return get_object_or_404(channels, pk=pk, owner_id=request.user.pk)


@login_required
def channel_list(request: HttpRequest) -> HttpResponse:
    channels = (
        NotificationChannel.objects.filter(owner_id=request.user.pk)
        .defer("config")
        .annotate(monitor_count=Count("monitors"))
        .order_by("name")
    )
    deliveries = (
        NotificationDelivery.objects.filter(channel__owner_id=request.user.pk)
        .select_related("channel", "incident__monitor")
        .defer("channel__config", "incident__monitor__headers")
        .order_by("-created_at", "-id")[:RECENT_DELIVERIES]
    )
    context = {
        "channels": channels,
        "deliveries": deliveries,
        "kinds": NotificationChannel.Kind.choices,
    }
    return render(request, "notifications/list.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def channel_create(request: HttpRequest, kind: str) -> HttpResponse:
    form_class = CHANNEL_FORMS.get(kind)
    if form_class is None:
        raise Http404
    form = form_class(request.POST or None, owner=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        channel = form.save()
        messages.success(
            request,
            _("Channel “%(name)s” created. Send a test notification to see if it works.")
            % {"name": channel.name},
        )
        return redirect("notifications:list")
    return render(request, "notifications/form.html", {"form": form, "channel": None})


@login_required
@require_http_methods(["GET", "POST"])
def channel_edit(request: HttpRequest, pk: int) -> HttpResponse:
    channel = _owned(request, pk)
    form_class = CHANNEL_FORMS[channel.kind]
    form = form_class(request.POST or None, instance=channel, owner=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Channel “%(name)s” saved.") % {"name": channel.name})
        return redirect("notifications:list")
    return render(request, "notifications/form.html", {"form": form, "channel": channel})


@login_required
@require_http_methods(["GET", "POST"])
def channel_delete(request: HttpRequest, pk: int) -> HttpResponse:
    channel = _owned(request, pk)
    if request.method == "POST":
        name = channel.name
        channel.delete()
        messages.success(request, _("Channel “%(name)s” deleted.") % {"name": name})
        return redirect("notifications:list")
    return render(request, "notifications/confirm_delete.html", {"channel": channel})


@login_required
@require_POST
def channel_test(request: HttpRequest, pk: int) -> HttpResponse:
    """Send a test message within the request, so its result can be shown right away."""
    channel = _owned(request, pk)
    try:
        outbox.send_test(channel)
    except SendError as exc:
        ok = False
        text = _("The test notification to “%(name)s” failed: %(error)s") % {
            "name": channel.name,
            "error": exc.detail,
        }
    else:
        ok = True
        text = _("Test notification sent to “%(name)s”.") % {"name": channel.name}

    if request.headers.get("HX-Request") == "true":
        return render(request, "notifications/partials/test_result.html", {"ok": ok, "text": text})
    (messages.success if ok else messages.error)(request, text)
    return redirect("notifications:list")
