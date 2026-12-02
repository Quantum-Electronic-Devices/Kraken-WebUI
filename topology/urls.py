"""URLs of the topology JSON API."""

from django.urls import URLPattern, path

from topology import views

app_name = "topology"

urlpatterns: list[URLPattern] = [
    path("graph/", views.graph, name="graph"),
]
