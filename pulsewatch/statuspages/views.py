"""Status pages: the screens to manage them and the page that visitors see."""

from datetime import timedelta
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from pulsewatch.accounts.permissions import editor_required
from pulsewatch.checks.charts import uptime_bar
from pulsewatch.checks.history import HISTORY_DAYS, daily_history
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors.maintenance import of_monitors
from pulsewatch.monitors.models import Monitor

from . import access
from .forms import StatusPageForm
from .models import StatusPage

RECENT_INCIDENTS = 10


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


# --- The page itself -----------------------------------------------------------------


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def status_page(request: HttpRequest, slug: str) -> HttpResponse:
    """What visitors see. Names, states and times only: no URL, host or cause of a failure."""
    page = get_object_or_404(StatusPage, slug=slug)
    if not access.may_view(request, page):
        return _ask_for_token(request, page)
    can_edit = request.user.is_authenticated and request.user.can_edit
    context = {"status_page": page, "can_edit": can_edit, **_status(page)}
    # The page polls itself (hx-trigger="every 60s").
    if _is_htmx(request):
        return render(request, "statuspages/partials/status.html", context)
    return render(request, "statuspages/page.html", context)


def _ask_for_token(request: HttpRequest, page: StatusPage) -> HttpResponse:
    # Pasting the whole link works too.
    token = request.POST.get("token", "").strip().rpartition("#")[2]
    if token and access.unlock(request, page, token):
        return redirect(page)
    # Not even the title: the visitor has not shown that they may see the page.
    return render(request, "statuspages/locked.html", {"wrong_token": bool(token)}, status=403)


def _status(page: StatusPage) -> dict[str, Any]:
    monitors = list(page.shown_monitors())
    maintenance = of_monitors(monitors)
    history = daily_history([monitor.pk for monitor in monitors])
    since = timezone.now() - timedelta(days=HISTORY_DAYS)
    incidents = (
        Incident.objects.filter(
            Q(resolved_at__isnull=True) | Q(resolved_at__gte=since), monitor__in=monitors
        )
        .select_related("monitor")
        .defer("monitor__headers")
        .order_by(F("resolved_at").desc(nulls_first=True), "-started_at")[:RECENT_INCIDENTS]
    )
    return {
        "overall": _overall(monitors),
        "services": [(monitor, uptime_bar(history[monitor.pk])) for monitor in monitors],
        # Only the names of the monitors on this page: a window may affect others too.
        "maintenance": [
            (period, [monitor.name for monitor in affected]) for period, affected in maintenance
        ],
        "incidents": incidents,
        "days": HISTORY_DAYS,
        "now": timezone.now(),
    }


def _overall(monitors: list[Monitor]) -> str:
    """up, partial, down, maintenance or unknown. Paused monitors do not count, and neither
    do new ones as long as another monitor has a result. A monitor in maintenance is not
    down: if no other one is, the page says that maintenance is going on."""
    maintenance = any(monitor.in_maintenance for monitor in monitors)
    active = {
        monitor.state
        for monitor in monitors
        if monitor.state != Monitor.State.PAUSED and not monitor.in_maintenance
    }
    if Monitor.State.DOWN in active:
        return "down" if active == {Monitor.State.DOWN} and not maintenance else "partial"
    if maintenance:
        return "maintenance"
    return "up" if Monitor.State.UP in active else "unknown"


# --- Management ------------------------------------------------------------------------


@login_required
def page_list(request: HttpRequest) -> HttpResponse:
    pages = StatusPage.objects.annotate(
        monitor_count=Count("monitors", filter=~Q(monitors__type=Monitor.Type.SSL))
    )
    return render(request, "statuspages/list.html", {"pages": pages.order_by("title")})


def _render_form(
    request: HttpRequest, form: StatusPageForm, page: StatusPage | None
) -> HttpResponse:
    context = {
        "form": form,
        "status_page": page,
        "link_prefix": request.build_absolute_uri("/status/"),
    }
    return render(request, "statuspages/form.html", context)


@editor_required
@never_cache
@require_http_methods(["GET", "POST"])
def page_create(request: HttpRequest) -> HttpResponse:
    form = StatusPageForm(request.POST or None, user=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        page = form.save()
        messages.success(request, _("Status page “%(title)s” created.") % {"title": page.title})
        return _after_save(request, page, form.new_token)
    return _render_form(request, form, None)


@editor_required
@never_cache
@require_http_methods(["GET", "POST"])
def page_edit(request: HttpRequest, pk: int) -> HttpResponse:
    page = get_object_or_404(StatusPage, pk=pk)
    form = StatusPageForm(request.POST or None, instance=page, user=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Status page “%(title)s” saved.") % {"title": page.title})
        return _after_save(request, page, form.new_token)
    return _render_form(request, form, page)


@editor_required
@never_cache
@require_POST
def page_new_link(request: HttpRequest, pk: int) -> HttpResponse:
    """Replace the private link. The old one stops working at once."""
    page = get_object_or_404(StatusPage, pk=pk)
    if page.is_public:
        return redirect("statuspages:edit", pk=page.pk)
    token = access.renew_token(page)
    page.save(update_fields=["access_token_hash", "updated_at"])
    return _after_save(request, page, token)


def _after_save(request: HttpRequest, page: StatusPage, token: str | None) -> HttpResponse:
    if token is None:
        return redirect("statuspages:list")
    # Shown in the answer to the POST, because the token is stored nowhere.
    link = f"{request.build_absolute_uri(page.get_absolute_url())}#{token}"
    return render(request, "statuspages/private_link.html", {"status_page": page, "link": link})


@editor_required
@require_http_methods(["GET", "POST"])
def page_delete(request: HttpRequest, pk: int) -> HttpResponse:
    page = get_object_or_404(StatusPage, pk=pk)
    if request.method == "POST":
        title = page.title
        page.delete()
        messages.success(request, _("Status page “%(title)s” deleted.") % {"title": title})
        return redirect("statuspages:list")
    return render(request, "statuspages/confirm_delete.html", {"status_page": page})
