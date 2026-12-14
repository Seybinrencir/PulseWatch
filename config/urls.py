from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from pulsewatch.accounts.forms import LoginForm
from pulsewatch.accounts.views import set_language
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
    path(
        "login/",
        auth_views.LoginView.as_view(
            authentication_form=LoginForm, redirect_authenticated_user=True
        ),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("i18n/setlang/", set_language, name="set_language"),
    path("admin/", admin.site.urls),
]
