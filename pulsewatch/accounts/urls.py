"""The screens to manage users. The other addresses of this app are in config/urls.py."""

from django.urls import path

from . import users

app_name = "users"

urlpatterns = [
    path("", users.user_list, name="list"),
    path("new/", users.user_create, name="create"),
    path("<int:pk>/edit/", users.user_edit, name="edit"),
    path("<int:pk>/password/", users.user_password, name="password"),
    path("<int:pk>/delete/", users.user_delete, name="delete"),
]
