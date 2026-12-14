"""The screens to manage status pages. The public address is in config/urls.py."""

from django.urls import path

from . import views

app_name = "statuspages"

urlpatterns = [
    path("", views.page_list, name="list"),
    path("new/", views.page_create, name="create"),
    path("<int:pk>/edit/", views.page_edit, name="edit"),
    path("<int:pk>/new-link/", views.page_new_link, name="new_link"),
    path("<int:pk>/delete/", views.page_delete, name="delete"),
]
