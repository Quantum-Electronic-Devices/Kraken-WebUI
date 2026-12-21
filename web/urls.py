"""URLs of the page shells."""

from django.urls import path

from web import admin_views, views

app_name = "web"

urlpatterns = [
    path("", views.topology, name="topology"),
    path("live/", views.live, name="live"),
    path("config/", views.config, name="config"),
    path("config/<slug:slug>/", views.config_list, name="config-list"),
    path("config/<slug:slug>/new/", views.config_edit, name="config-new"),
    path("config/<slug:slug>/<uuid:doc_id>/", views.config_edit, name="config-edit"),
    path("admin/", admin_views.index, name="admin"),
    path("admin/settings/", admin_views.settings_page, name="admin-settings"),
    path("admin/backup/", admin_views.backup_page, name="admin-backup"),
    path("admin/users/", admin_views.users_page, name="admin-users"),
]
