"""URLs of the admin settings JSON API."""

from django.urls import path

from . import views

app_name = "service"

urlpatterns = [
    path("settings/", views.settings_view, name="settings"),
    path("settings/test/", views.test_connection, name="test"),
    path("settings/test-email/", views.test_email, name="test-email"),
    path("users/", views.users, name="users"),
    path("users/<uuid:user_id>/", views.user_detail, name="user"),
    path("users/<uuid:user_id>/welcome/", views.user_welcome, name="user-welcome"),
]
