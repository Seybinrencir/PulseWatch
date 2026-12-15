"""Monitor screens. Every view works without JavaScript; HTMX only swaps fragments.

All users see all monitors. Who may change them is in accounts/permissions.py.
"""

from datetime import timedelta
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Page, Paginator
from django.db import transaction
from django.db.models import Avg, Count, OuterRef, Q, QuerySet, Subquery
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from django.views.decorators.vary import vary_on_headers

from pulsewatch.accounts.permissions import editor_required
from pulsewatch.checks.charts import DEFAULT_PERIOD, PERIODS, response_chart, uptime_bar
from pulsewatch.checks.history import daily_history, uptime_percent
from pulsewatch.checks.models import CheckResult
from pulsewatch.checks.services import run_check
from pulsewatch.incidents.models import Incident

from . import transfer
from .forms import ImportForm, MaintenanceWindowForm, MonitorForm
from .maintenance import active_periods, maintenance_end, monitors_of, next_period, upcoming
from .models import MaintenanceWindow, Monitor
from .services import pause_monitor, resume_monitor

RESULTS_PER_PAGE = 25
RECENT_INCIDENTS = 10
# "Check now" is ignored when the last check is younger than this.
CHECK_NOW_COOLDOWN = timedelta(seconds=5)


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request") == "true"


def _with_last_result(monitors: QuerySet[Monitor]) -> list[Monitor]:
    """Attach `last_result` to each monitor with two queries in total."""
    latest = CheckResult.objects.filter(monitor=OuterRef("pk")).order_by("-checked_at", "-id")
    rows: list[Monitor] = list(monitors.annotate(last_result_id=Subquery(latest.values("id")[:1])))
    results = CheckResult.objects.in_bulk(
        [m.last_result_id for m in rows if m.last_result_id]  # type: ignore[attr-defined]
    )
    for monitor in rows:
        monitor.last_result = results.get(monitor.last_result_id)  # type: ignore[attr-defined]
    return rows


def _stats(monitor: Monitor) -> dict[str, Any]:
    since = timezone.now() - timedelta(hours=24)
    agg = CheckResult.objects.filter(monitor=monitor, checked_at__gte=since).aggregate(
        total=Count("id"),
        ok_count=Count("id", filter=Q(ok=True)),
        avg_ms=Avg("response_ms", filter=Q(ok=True)),
    )
    total = agg["total"]
    return {
        "total": total,
        "uptime": uptime_percent(agg["ok_count"], total),
        "avg_ms": round(agg["avg_ms"]) if agg["avg_ms"] is not None else None,
    }


def _results_page(request: HttpRequest, monitor: Monitor) -> Page[CheckResult]:
    results = monitor.results.order_by("-checked_at", "-id")  # type: ignore[attr-defined]
    return Paginator(results, RESULTS_PER_PAGE).get_page(request.GET.get("page"))


def _chart_context(request: HttpRequest, monitor: Monitor) -> dict[str, Any]:
    period = request.POST.get("period") or request.GET.get("period", "")
    chart = response_chart(monitor, period if period in PERIODS else DEFAULT_PERIOD)
    return {"monitor": monitor, "chart": chart, "periods": PERIODS}


def _results_context(request: HttpRequest, monitor: Monitor) -> dict[str, Any]:
    end = maintenance_end(monitor.pk)
    monitor.in_maintenance = end is not None
    return {
        **_chart_context(request, monitor),
        "maintenance_end": end,
        "page": _results_page(request, monitor),
        "stats": _stats(monitor),
        "uptime_bar": uptime_bar(daily_history([monitor.pk])[monitor.pk]),
        "incidents": monitor.incidents.order_by("-started_at")[:RECENT_INCIDENTS],  # type: ignore[attr-defined]
    }


# A fragment has the same URL as its page: Vary keeps the browser from showing a cached
# fragment instead of the page, for example when a closed tab is opened again.
@vary_on_headers("HX-Request")
@login_required
def dashboard(request: HttpRequest) -> HttpResponse:
    """Home page: state summary, open and recent incidents, every monitor."""
    monitors = _with_last_result(Monitor.objects.order_by("name"))
    maintenance = active_periods()
    in_maintenance = monitors_of(maintenance)
    counts = {state: 0 for state in Monitor.State.values}
    for monitor in monitors:
        counts[monitor.state] += 1
        monitor.in_maintenance = monitor.pk in in_maintenance
    incidents = Incident.objects.select_related("monitor")
    context = {
        "monitors": monitors,
        "maintenance": maintenance,
        "counts": counts,
        "open_incidents": incidents.filter(resolved_at__isnull=True).order_by("-started_at"),
        "recent_incidents": incidents.filter(resolved_at__isnull=False).order_by("-resolved_at")[
            :RECENT_INCIDENTS
        ],
    }
    # The page polls itself (hx-trigger="every 30s") to show what the workers did.
    if _is_htmx(request) and request.headers.get("HX-Target") == "dashboard":
        return render(request, "monitors/partials/dashboard.html", context)
    return render(request, "monitors/list.html", context)


@vary_on_headers("HX-Request")
@login_required
def monitor_detail(request: HttpRequest, pk: int) -> HttpResponse:
    monitor = get_object_or_404(Monitor, pk=pk)
    if _is_htmx(request) and request.headers.get("HX-Target") == "response-chart":
        context = _chart_context(request, monitor)
        return render(request, "monitors/partials/response_chart.html", context)
    context = _results_context(request, monitor)
    if _is_htmx(request) and request.headers.get("HX-Target") == "results-section":
        return render(request, "monitors/partials/results_section.html", context)
    context["channels"] = monitor.channels.defer("config").order_by("name")  # type: ignore[attr-defined]
    windows = monitor.maintenance_windows.all()  # type: ignore[attr-defined]
    context["maintenance"] = upcoming(windows, within=None)
    return render(request, "monitors/detail.html", context)


@editor_required
@require_http_methods(["GET", "POST"])
def monitor_create(request: HttpRequest) -> HttpResponse:
    form = MonitorForm(request.POST or None, user=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        monitor = form.save()
        messages.success(request, _("Monitor “%(name)s” created.") % {"name": monitor.name})
        return redirect("monitors:detail", pk=monitor.pk)
    return render(request, "monitors/form.html", {"form": form, "monitor": None})


@editor_required
@require_http_methods(["GET", "POST"])
def monitor_edit(request: HttpRequest, pk: int) -> HttpResponse:
    monitor = get_object_or_404(Monitor, pk=pk)
    form = MonitorForm(request.POST or None, instance=monitor, user=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Monitor “%(name)s” saved.") % {"name": monitor.name})
        return redirect("monitors:detail", pk=monitor.pk)
    return render(request, "monitors/form.html", {"form": form, "monitor": monitor})


@editor_required
@require_http_methods(["GET", "POST"])
def monitor_delete(request: HttpRequest, pk: int) -> HttpResponse:
    monitor = get_object_or_404(Monitor, pk=pk)
    if request.method == "POST":
        name = monitor.name
        monitor.delete()
        messages.success(request, _("Monitor “%(name)s” deleted.") % {"name": name})
        return redirect("home")
    result_count = monitor.results.count()  # type: ignore[attr-defined]
    return render(
        request, "monitors/confirm_delete.html", {"monitor": monitor, "result_count": result_count}
    )


@editor_required
@require_POST
def monitor_check(request: HttpRequest, pk: int) -> HttpResponse:
    """Run a check right away ("Check now")."""
    monitor = get_object_or_404(Monitor, pk=pk)
    recently = monitor.last_checked_at and (
        timezone.now() - monitor.last_checked_at < CHECK_NOW_COOLDOWN
    )
    if not recently:
        run_check(monitor)

    if _is_htmx(request):
        if request.POST.get("from") == "list":
            (row,) = _with_last_result(Monitor.objects.filter(pk=monitor.pk))
            row.in_maintenance = maintenance_end(row.pk) is not None
            return render(request, "monitors/partials/monitor_row.html", {"monitor": row})
        return render(
            request, "monitors/partials/results_section.html", _results_context(request, monitor)
        )
    return _redirect_back(request, monitor)


@editor_required
@require_POST
def monitor_toggle_pause(request: HttpRequest, pk: int) -> HttpResponse:
    monitor = get_object_or_404(Monitor, pk=pk)
    if monitor.is_active:
        pause_monitor(monitor)
        messages.success(request, _("Monitor “%(name)s” paused.") % {"name": monitor.name})
    else:
        resume_monitor(monitor)
        messages.success(request, _("Monitor “%(name)s” resumed.") % {"name": monitor.name})
    return _redirect_back(request, monitor)


def _redirect_back(request: HttpRequest, monitor: Monitor) -> HttpResponse:
    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("monitors:detail", pk=monitor.pk)


@login_required
@require_safe
def monitor_export(request: HttpRequest) -> HttpResponse:
    """All monitors as a YAML file, see transfer.py."""
    response = HttpResponse(transfer.export_yaml(), content_type=transfer.CONTENT_TYPE)
    response["Content-Disposition"] = f'attachment; filename="{transfer.FILENAME}"'
    return response


@editor_required
@require_http_methods(["GET", "POST"])
def monitor_import(request: HttpRequest) -> HttpResponse:
    """Show what a YAML file would change; save it when its text comes back confirmed."""
    posted = request.method == "POST"
    form = ImportForm(request.POST if posted else None, request.FILES if posted else None)
    plan, content = None, ""
    if posted and form.is_valid():
        content = form.cleaned_data["content"]
        with transaction.atomic():  # what is shown is what is saved
            plan = transfer.plan_import(content, request.user)  # type: ignore[arg-type]
            if plan.ok and not form.is_upload:
                transfer.apply_import(plan)
                messages.success(
                    request,
                    _("Import done: %(added)d added, %(changed)d changed, %(kept)d unchanged.")
                    % {
                        "added": plan.count("add"),
                        "changed": plan.count("change"),
                        "kept": plan.count("keep"),
                    },
                )
                return redirect("home")
        form = ImportForm()  # for another file
    pending = plan.count("add") + plan.count("change") if plan else 0
    context = {"form": form, "plan": plan, "content": content, "pending": pending}
    return render(request, "monitors/import.html", context)


# --- Maintenance windows ---------------------------------------------------------------


@login_required
def maintenance_list(request: HttpRequest) -> HttpResponse:
    """Running windows first, then those to come, soonest first, then those that are over."""
    now = timezone.now()
    windows = MaintenanceWindow.objects.annotate(monitor_count=Count("monitors"))
    rows = [(window, next_period(window, now)) for window in windows]

    def order(row: tuple[MaintenanceWindow, Any]) -> tuple[int, float]:
        window, period = row
        if period is None:  # over: the last one first
            return 2, -(window.ends_at or now).timestamp()
        return (0 if period.is_active(now) else 1), period.starts_at.timestamp()

    context = {"rows": sorted(rows, key=order), "now": now}
    return render(request, "monitors/maintenance_list.html", context)


def _maintenance_form(request: HttpRequest, window: MaintenanceWindow | None) -> HttpResponse:
    form = MaintenanceWindowForm(request.POST or None, instance=window, user=request.user)  # type: ignore[arg-type]
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        message = (
            _("Maintenance window “%(title)s” saved.")
            if window
            else _("Maintenance window “%(title)s” added.")
        )
        messages.success(request, message % {"title": saved.title})
        return redirect("monitors:maintenance_list")
    return render(request, "monitors/maintenance_form.html", {"form": form, "window": window})


@editor_required
@require_http_methods(["GET", "POST"])
def maintenance_create(request: HttpRequest) -> HttpResponse:
    return _maintenance_form(request, None)


@editor_required
@require_http_methods(["GET", "POST"])
def maintenance_edit(request: HttpRequest, pk: int) -> HttpResponse:
    return _maintenance_form(request, get_object_or_404(MaintenanceWindow, pk=pk))


@editor_required
@require_http_methods(["GET", "POST"])
def maintenance_delete(request: HttpRequest, pk: int) -> HttpResponse:
    window = get_object_or_404(MaintenanceWindow, pk=pk)
    if request.method == "POST":
        window.delete()
        messages.success(
            request, _("Maintenance window “%(title)s” deleted.") % {"title": window.title}
        )
        return redirect("monitors:maintenance_list")
    return render(request, "monitors/maintenance_delete.html", {"window": window})
