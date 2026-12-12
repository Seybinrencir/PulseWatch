from django.contrib import admin
from django.http import HttpRequest

from .models import CheckResult, DailyStat


@admin.register(CheckResult)
class CheckResultAdmin(admin.ModelAdmin):
    """Read-only: results are written by checks, never by hand."""

    list_display = ("monitor", "checked_at", "ok", "status_code", "response_ms", "error_type")
    list_filter = ("ok", "error_type")
    list_select_related = ("monitor",)
    date_hierarchy = "checked_at"
    search_fields = ("monitor__name",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: CheckResult | None = None) -> bool:
        return False


@admin.register(DailyStat)
class DailyStatAdmin(admin.ModelAdmin):
    """Read-only: written by the nightly retention task."""

    list_display = ("monitor", "day", "total", "ok_count", "avg_ms", "p95_ms")
    list_select_related = ("monitor",)
    date_hierarchy = "day"
    search_fields = ("monitor__name",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: DailyStat | None = None) -> bool:
        return False
