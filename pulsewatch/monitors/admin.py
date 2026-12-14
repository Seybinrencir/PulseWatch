from django.contrib import admin

from .models import Monitor


@admin.register(Monitor)
class MonitorAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "target", "state", "interval_s", "is_active", "owner")
    list_filter = ("type", "state", "is_active")
    search_fields = ("name", "url", "host")
    # Encrypted secrets are edited in the monitor form, never shown in the admin.
    exclude = ("headers",)
    readonly_fields = (
        "state",
        "consecutive_failures",
        "consecutive_successes",
        "last_checked_at",
        "cert_expires_at",
        "created_at",
        "updated_at",
    )
