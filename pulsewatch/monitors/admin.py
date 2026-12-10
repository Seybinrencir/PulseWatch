from django.contrib import admin

from .models import Monitor


@admin.register(Monitor)
class MonitorAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "url", "state", "interval_s", "is_active", "owner")
    list_filter = ("type", "state", "is_active")
    search_fields = ("name", "url", "host")
    readonly_fields = (
        "state",
        "consecutive_failures",
        "consecutive_successes",
        "last_checked_at",
        "created_at",
        "updated_at",
    )
