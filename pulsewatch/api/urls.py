"""The REST API, version 1. /metrics is in config/urls.py."""

from django.urls import path

from . import views

app_name = "api"

urlpatterns = [
    path("", views.Root.as_view(), name="root"),
    path("openapi.json", views.OpenApi.as_view(), name="openapi"),
    path("monitors/", views.Monitors.as_view(), name="monitors"),
    path("monitors/export/", views.MonitorExport.as_view(), name="monitor_export"),
    path("monitors/import/", views.MonitorImport.as_view(), name="monitor_import"),
    path("monitors/<int:pk>/", views.MonitorDetail.as_view(), name="monitor"),
    path("monitors/<int:pk>/check/", views.MonitorCheck.as_view(), name="monitor_check"),
    path("monitors/<int:pk>/results/", views.MonitorResults.as_view(), name="monitor_results"),
    path("incidents/", views.Incidents.as_view(), name="incidents"),
    path("channels/", views.Channels.as_view(), name="channels"),
    path("maintenance-windows/", views.MaintenanceWindows.as_view(), name="maintenance_windows"),
    path(
        "maintenance-windows/<int:pk>/",
        views.MaintenanceWindowDetail.as_view(),
        name="maintenance_window",
    ),
]
