from django.urls import path

from . import views

app_name = "monitors"

urlpatterns = [
    path("new/", views.monitor_create, name="create"),
    path("export/", views.monitor_export, name="export"),
    path("import/", views.monitor_import, name="import"),
    path("maintenance/", views.maintenance_list, name="maintenance_list"),
    path("maintenance/new/", views.maintenance_create, name="maintenance_create"),
    path("maintenance/<int:pk>/edit/", views.maintenance_edit, name="maintenance_edit"),
    path("maintenance/<int:pk>/delete/", views.maintenance_delete, name="maintenance_delete"),
    path("<int:pk>/", views.monitor_detail, name="detail"),
    path("<int:pk>/edit/", views.monitor_edit, name="edit"),
    path("<int:pk>/delete/", views.monitor_delete, name="delete"),
    path("<int:pk>/check/", views.monitor_check, name="check"),
    path("<int:pk>/pause/", views.monitor_toggle_pause, name="toggle_pause"),
]
