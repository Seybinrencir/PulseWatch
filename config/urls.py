from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from pulsewatch.accounts import first_run
from pulsewatch.accounts.views import LoginView, account, set_language
from pulsewatch.core.views import healthz
from pulsewatch.monitors.views import dashboard
from pulsewatch.statuspages.views import status_page

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("", dashboard, name="home"),
    path("monitors/", include("pulsewatch.monitors.urls")),
    path("notifications/", include("pulsewatch.notifications.urls")),
    path("status-pages/", include("pulsewatch.statuspages.urls")),
    path("status/<slug:slug>/", status_page, name="status_page"),
    path("users/", include("pulsewatch.accounts.urls")),
    path("account/", account, name="account"),
    path("setup/", first_run.administrator, name="setup"),
    path("setup/monitor/", first_run.first_monitor, name="setup_monitor"),
    path("setup/notifications/", first_run.first_channel, name="setup_notifications"),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("i18n/setlang/", set_language, name="set_language"),
    path("admin/", admin.site.urls),
]
