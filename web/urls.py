"""URLs of the page shells."""

from django.urls import path

from web import views

app_name = "web"

urlpatterns = [
    path("", views.topology, name="topology"),
    path("live/", views.live, name="live"),
    path("config/", views.config, name="config"),
    path("config/<slug:slug>/", views.config_list, name="config-list"),
    path("config/<slug:slug>/new/", views.config_edit, name="config-new"),
    path("config/<slug:slug>/<uuid:doc_id>/", views.config_edit, name="config-edit"),
]
