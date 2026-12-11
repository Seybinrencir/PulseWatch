from django.contrib import admin
from django.http import HttpRequest

from .models import CheckResult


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
