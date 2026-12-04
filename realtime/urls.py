"""URLs of the realtime JSON API."""

from django.urls import URLPattern, path

from realtime import views

app_name = "realtime"

urlpatterns: list[URLPattern] = [
    path("stream/", views.stream, name="stream"),
    path("channels/", views.channels, name="channels"),
    path("history/", views.history, name="history"),
    path("devices/", views.devices, name="devices"),
    path("status/", views.status, name="status"),
]
