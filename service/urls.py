"""URLs of the admin JSON API: the settings, the users and the backups."""

from django.urls import path

from . import backup_views, views

app_name = "service"

urlpatterns = [
    path("settings/", views.settings_view, name="settings"),
    path("settings/test/", views.test_connection, name="test"),
    path("settings/test-email/", views.test_email, name="test-email"),
    path("backup/config/", backup_views.config, name="backup-config"),
    path("backup/config/restore/", backup_views.restore_config, name="restore-config"),
    path("backup/sensors/", backup_views.sensors, name="backup-sensors"),
    path("backup/sensors/restore/", backup_views.restore_sensors, name="restore-sensors"),
    path("users/", views.users, name="users"),
    path("users/<uuid:user_id>/", views.user_detail, name="user"),
    path("users/<uuid:user_id>/welcome/", views.user_welcome, name="user-welcome"),
]
