"""The REST API (AGENTS.md 5.12). Every view here derives from ApiView.

Requests carry a token instead of a session: `Authorization: Bearer pw_...`. GET is open to
every role; everything else needs a role that may edit. Answers are JSON, errors too:
{"error": "<code>", "detail": "<text in the user's language>"}.
"""

import functools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from django.conf import settings
from django.core.paginator import InvalidPage, Paginator
from django.db import transaction
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from pulsewatch.accounts import tokens
from pulsewatch.accounts.models import User
from pulsewatch.checks.models import CheckResult
from pulsewatch.checks.services import run_check
from pulsewatch.incidents.models import Incident
from pulsewatch.monitors import transfer
from pulsewatch.monitors.data import MaintenanceWindowData, MonitorData
from pulsewatch.monitors.maintenance import monitors_in_maintenance
from pulsewatch.monitors.models import MaintenanceWindow, Monitor
from pulsewatch.monitors.views import CHECK_NOW_COOLDOWN
from pulsewatch.notifications.models import NotificationChannel

from .serializers import (
    READ_ONLY,
    WINDOW_READ_ONLY,
    channel_json,
    channel_links,
    incident_json,
    monitor_json,
    result_json,
    window_json,
    window_links,
)

PAGE_SIZE = 100
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
OPENAPI = Path(__file__).resolve().parent / "openapi.yaml"


class ApiError(Exception):
    """Ends a request with an error answer."""

    def __init__(self, status: int, code: str, detail: str, **extra: Any) -> None:
        super().__init__(code)
        self.status, self.code, self.detail, self.extra = status, code, detail, extra

    def response(self) -> JsonResponse:
        body = {"error": self.code, "detail": self.detail, **self.extra}
        response = JsonResponse(body, status=self.status)
        if self.status == 401:
            response["WWW-Authenticate"] = 'Bearer realm="PulseWatch"'  # RFC 6750
        return response


def token_user(request: HttpRequest) -> User | None:
    scheme, _space, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    return tokens.authenticate(value.strip())


# Sessions do not count here, so there is nothing that a forged request could use.
@method_decorator(csrf_exempt, name="dispatch")
class ApiView(View):
    """Authenticates the token, checks the role and turns errors into JSON."""

    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        try:
            response = self._answer(request, *args, **kwargs)
        except ApiError as exc:
            response = exc.response()
        add_never_cache_headers(response)
        return response

    def _answer(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        user = token_user(request)
        if user is None:
            raise ApiError(
                401,
                "unauthorized",
                _("Send a valid API token in the header Authorization: Bearer <token>."),
            )
        request.user = user
        translation.activate(user.language)
        request.LANGUAGE_CODE = user.language  # type: ignore[attr-defined]

        method = request.method.lower() if request.method else ""
        handler: Callable[..., HttpResponse] | None = (
            getattr(self, method, None) if method in self.http_method_names else None
        )
        if handler is None:
            return self.http_method_not_allowed(request)
        if request.method not in SAFE_METHODS and not user.can_edit:
            raise ApiError(403, "forbidden", _("Your role may only read."))
        try:
            return handler(request, *args, **kwargs)
        except Http404:
            raise ApiError(404, "not_found", _("Not found.")) from None

    def http_method_not_allowed(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        error = ApiError(405, "method_not_allowed", _("This method is not allowed here."))
        response = error.response()
        allowed = [name.upper() for name in self.http_method_names if hasattr(self, name)]
        response["Allow"] = ", ".join(allowed)
        return response


def read_object(request: HttpRequest) -> dict[str, Any]:
    """The JSON object in the body of the request."""
    if request.content_type != "application/json":
        raise ApiError(
            415, "unsupported_media_type", _("Send JSON with Content-Type: application/json.")
        )
    try:
        data = json.loads(request.body)
        # Fails on lone surrogates ("\ud800"), which no database can store.
        json.dumps(data, ensure_ascii=False).encode()
    except (ValueError, RecursionError):  # RecursionError: nested too deeply
        raise ApiError(400, "invalid_json", _("The body is not valid JSON.")) from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", _("Send a JSON object."))
    return data


def flag(request: HttpRequest, name: str) -> bool | None:
    """A yes/no parameter of the query string; None when it is missing."""
    value = request.GET.get(name, "").lower()
    if not value:
        return None
    if value in ("1", "true", "yes"):
        return True
    if value in ("0", "false", "no"):
        return False
    raise ApiError(400, "invalid_parameter", _("%(name)s must be true or false.") % {"name": name})


def paginate(
    request: HttpRequest, items: QuerySet[Any], to_json: Callable[[Any], dict[str, Any]]
) -> dict[str, Any]:
    paginator = Paginator(items, PAGE_SIZE)
    try:
        page = paginator.page(request.GET.get("page") or 1)
    except InvalidPage:
        raise Http404 from None

    def link(number: int) -> str:
        query = request.GET.copy()
        query["page"] = str(number)
        return request.build_absolute_uri(f"{request.path}?{query.urlencode()}")

    return {
        "count": paginator.count,
        "next": link(page.next_page_number()) if page.has_next() else None,
        "previous": link(page.previous_page_number()) if page.has_previous() else None,
        "results": [to_json(item) for item in page],
    }


def save_monitor(data: MonitorData) -> Monitor:
    if not data.is_valid():
        raise ApiError(
            400, "invalid", _("Some values are not valid; see fields."), fields=data.errors
        )
    return data.save()


def save_window(data: MaintenanceWindowData) -> MaintenanceWindow:
    if not data.is_valid():
        raise ApiError(
            400, "invalid", _("Some values are not valid; see fields."), fields=data.errors
        )
    return data.save()


def writable(values: dict[str, Any], read_only: frozenset[str] = READ_ONLY) -> dict[str, Any]:
    """What a client may change. What it got from a GET may come back unchanged."""
    return {key: value for key, value in values.items() if key not in read_only}


# --- Endpoints ---------------------------------------------------------------------------


class Root(ApiView):
    """Whether a token works, and whose it is."""

    def get(self, request: HttpRequest) -> HttpResponse:
        user: User = request.user  # type: ignore[assignment]
        return JsonResponse(
            {
                "version": settings.PULSEWATCH_VERSION,
                "user": {"username": user.username, "role": user.role},
            }
        )


@functools.cache
def openapi_document() -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(OPENAPI.read_text(encoding="utf-8"))
    return document


class OpenApi(ApiView):
    """openapi.yaml as JSON, with the version of this installation."""

    def get(self, request: HttpRequest) -> HttpResponse:
        document = openapi_document()
        info = {**document["info"], "version": settings.PULSEWATCH_VERSION}
        return JsonResponse({**document, "info": info})


class Monitors(ApiView):
    def get(self, request: HttpRequest) -> HttpResponse:
        by_monitor, _by_channel = channel_links()
        maintenance = monitors_in_maintenance()
        monitors = Monitor.objects.order_by("name", "pk")
        return JsonResponse(
            {
                "monitors": [
                    monitor_json(monitor, by_monitor[monitor.pk], monitor.pk in maintenance)
                    for monitor in monitors
                ]
            }
        )

    def post(self, request: HttpRequest) -> HttpResponse:
        data = MonitorData(writable(read_object(request)), user=request.user)  # type: ignore[arg-type]
        monitor = save_monitor(data)
        location = reverse("api:monitor", args=[monitor.pk])
        return JsonResponse(monitor_json(monitor), status=201, headers={"Location": location})


class MonitorDetail(ApiView):
    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        return JsonResponse(monitor_json(get_object_or_404(Monitor, pk=pk)))

    def patch(self, request: HttpRequest, pk: int) -> HttpResponse:
        monitor = get_object_or_404(Monitor, pk=pk)
        values = writable(read_object(request))
        data = MonitorData(values, user=request.user, monitor=monitor)  # type: ignore[arg-type]
        return JsonResponse(monitor_json(save_monitor(data)))

    def delete(self, request: HttpRequest, pk: int) -> HttpResponse:
        get_object_or_404(Monitor, pk=pk).delete()
        return HttpResponse(status=204)


class MonitorCheck(ApiView):
    """Check now. Within a few seconds of the last check, that one's result is returned."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        monitor = get_object_or_404(Monitor, pk=pk)
        recently = monitor.last_checked_at and (
            timezone.now() - monitor.last_checked_at < CHECK_NOW_COOLDOWN
        )
        result = None if recently else run_check(monitor)
        if result is None:  # checked a moment ago, or deleted meanwhile
            latest = CheckResult.objects.filter(monitor=monitor).order_by("-checked_at", "-id")
            result = latest.first()
        if result is None:
            raise Http404
        return JsonResponse({"result": result_json(result), "monitor": monitor_json(monitor)})


class MonitorResults(ApiView):
    """The check results of a monitor, newest first."""

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        monitor = get_object_or_404(Monitor.objects.only("pk"), pk=pk)
        results = CheckResult.objects.filter(monitor=monitor).order_by("-checked_at", "-id")
        return JsonResponse(paginate(request, results, result_json))


class Incidents(ApiView):
    """Newest first. ?monitor=<id> and ?open=true|false narrow them down."""

    def get(self, request: HttpRequest) -> HttpResponse:
        incidents = Incident.objects.select_related("monitor").defer("monitor__headers")
        monitor = request.GET.get("monitor")
        if monitor is not None:
            if not monitor.isdigit():
                raise ApiError(400, "invalid_parameter", _("monitor must be the ID of a monitor."))
            incidents = incidents.filter(monitor_id=int(monitor))
        is_open = flag(request, "open")
        if is_open is not None:
            incidents = incidents.filter(resolved_at__isnull=is_open)
        incidents = incidents.order_by("-started_at", "-id")
        return JsonResponse(paginate(request, incidents, incident_json))


class Channels(ApiView):
    def get(self, request: HttpRequest) -> HttpResponse:
        _by_monitor, by_channel = channel_links()
        channels = NotificationChannel.objects.defer("config").order_by("name", "pk")
        return JsonResponse(
            {"channels": [channel_json(channel, by_channel[channel.pk]) for channel in channels]}
        )


class MaintenanceWindows(ApiView):
    def get(self, request: HttpRequest) -> HttpResponse:
        now, by_window = timezone.now(), window_links()
        windows = MaintenanceWindow.objects.order_by("title", "pk")
        return JsonResponse(
            {"maintenance_windows": [window_json(w, by_window[w.pk], now) for w in windows]}
        )

    def post(self, request: HttpRequest) -> HttpResponse:
        values = writable(read_object(request), WINDOW_READ_ONLY)
        window = save_window(MaintenanceWindowData(values, user=request.user))  # type: ignore[arg-type]
        location = reverse("api:maintenance_window", args=[window.pk])
        return JsonResponse(window_json(window), status=201, headers={"Location": location})


class MaintenanceWindowDetail(ApiView):
    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        return JsonResponse(window_json(get_object_or_404(MaintenanceWindow, pk=pk)))

    def patch(self, request: HttpRequest, pk: int) -> HttpResponse:
        window = get_object_or_404(MaintenanceWindow, pk=pk)
        values = writable(read_object(request), WINDOW_READ_ONLY)
        data = MaintenanceWindowData(values, user=request.user, window=window)  # type: ignore[arg-type]
        return JsonResponse(window_json(save_window(data)))

    def delete(self, request: HttpRequest, pk: int) -> HttpResponse:
        get_object_or_404(MaintenanceWindow, pk=pk).delete()
        return HttpResponse(status=204)


class MonitorExport(ApiView):
    """All monitors as YAML, as the export on the dashboard."""

    def get(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse(transfer.export_yaml(), content_type=transfer.CONTENT_TYPE)


class MonitorImport(ApiView):
    """A YAML file in the body, as the import on the dashboard. ?dry_run=true saves nothing."""

    def post(self, request: HttpRequest) -> HttpResponse:
        dry_run = bool(flag(request, "dry_run"))
        with transaction.atomic():
            plan = transfer.plan_import(request.body, request.user)  # type: ignore[arg-type]
            applied = plan.ok and not dry_run
            if applied:
                transfer.apply_import(plan)
        body = {
            "ok": plan.ok,
            "applied": applied,
            "errors": plan.errors,
            "monitors": [
                {
                    "name": entry.name,
                    "action": entry.action,
                    "changes": entry.changes,
                    "errors": entry.errors,
                }
                for entry in plan.entries
            ],
        }
        return JsonResponse(body, status=200 if plan.ok else 400)
