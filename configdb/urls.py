"""URLs of the configdb JSON API."""

from django.urls import path

from . import views

app_name = "configdb"

urlpatterns = [
    path("schema/", views.schema, name="schema"),
    # Before <slug:slug>/, which would match "stream" too
    path("stream/", views.stream, name="stream"),
    path("<slug:slug>/", views.collection, name="collection"),
    path("<slug:slug>/<uuid:doc_id>/", views.document, name="document"),
]
