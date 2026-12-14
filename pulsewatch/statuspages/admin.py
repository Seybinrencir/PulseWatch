from django.contrib import admin

from .models import StatusPage


@admin.register(StatusPage)
class StatusPageAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "is_public", "owner")
    list_filter = ("is_public",)
    search_fields = ("title", "slug")
    readonly_fields = ("created_at", "updated_at")
