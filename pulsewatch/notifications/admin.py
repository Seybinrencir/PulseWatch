from django.contrib import admin
from django.http import HttpRequest

from .models import NotificationChannel, NotificationDelivery


@admin.register(NotificationChannel)
class NotificationChannelAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "language", "is_active", "owner")
    list_filter = ("kind", "is_active")
    search_fields = ("name",)
    # Encrypted secrets are edited in the channel form, never shown in the admin.
    exclude = ("config",)
    readonly_fields = ("kind", "created_at", "updated_at")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False  # a channel without its config would be useless


@admin.register(NotificationDelivery)
class NotificationDeliveryAdmin(admin.ModelAdmin):
    """Read-only: the outbox is written by the check loop and the worker."""

    list_display = ("created_at", "channel", "event", "status", "attempts", "last_error")
    list_filter = ("status", "event")
    list_select_related = ("channel",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: NotificationDelivery | None = None
    ) -> bool:
        return False
