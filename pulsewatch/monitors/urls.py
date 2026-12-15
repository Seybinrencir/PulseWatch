from django.urls import path

from . import views

app_name = "monitors"

urlpatterns = [
    path("new/", views.monitor_create, name="create"),
    path("export/", views.monitor_export, name="export"),
    path("import/", views.monitor_import, name="import"),
    path("<int:pk>/", views.monitor_detail, name="detail"),
    path("<int:pk>/edit/", views.monitor_edit, name="edit"),
    path("<int:pk>/delete/", views.monitor_delete, name="delete"),
    path("<int:pk>/check/", views.monitor_check, name="check"),
    path("<int:pk>/pause/", views.monitor_toggle_pause, name="toggle_pause"),
]
