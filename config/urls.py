from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from pulsewatch.accounts import first_run
from pulsewatch.accounts.views import (
    LoginView,
    account,
    set_language,
    token_create,
    token_delete,
)
from pulsewatch.api.metrics import Metrics
from pulsewatch.core.views import healthz
from pulsewatch.monitors.views import dashboard
from pulsewatch.statuspages.views import status_page

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("metrics", Metrics.as_view(), name="metrics"),
    path("api/v1/", include("pulsewatch.api.urls")),
    path("", dashboard, name="home"),
    path("monitors/", include("pulsewatch.monitors.urls")),
    path("notifications/", include("pulsewatch.notifications.urls")),
    path("status-pages/", include("pulsewatch.statuspages.urls")),
    path("status/<slug:slug>/", status_page, name="status_page"),
    path("users/", include("pulsewatch.accounts.urls")),
    path("account/", account, name="account"),
    path("account/tokens/new/", token_create, name="account_token_create"),
    path("account/tokens/<int:pk>/delete/", token_delete, name="account_token_delete"),
    path("setup/", first_run.administrator, name="setup"),
    path("setup/monitor/", first_run.first_monitor, name="setup_monitor"),
    path("setup/notifications/", first_run.first_channel, name="setup_notifications"),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("i18n/setlang/", set_language, name="set_language"),
    path("admin/", admin.site.urls),
]

handler404 = "pulsewatch.core.views.page_not_found"
handler500 = "pulsewatch.core.views.server_error"
