from django.contrib import admin
from django.http import HttpRequest

from .models import Incident


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    """Read-only: incidents are opened and closed by the state machine."""

    list_display = ("monitor", "started_at", "resolved_at", "cause")
    list_filter = ("cause",)
    list_select_related = ("monitor",)
    date_hierarchy = "started_at"
    search_fields = ("monitor__name",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Incident | None = None) -> bool:
        return False
