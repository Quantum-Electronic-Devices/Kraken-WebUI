"""URLs of the configdb JSON API."""

from django.urls import path

from . import views

app_name = "configdb"

urlpatterns = [
    path("schema/", views.schema, name="schema"),
    path("stored-data/", views.stored_data, name="stored_data"),
    path("<slug:slug>/", views.collection, name="collection"),
    path("<slug:slug>/<uuid:doc_id>/", views.document, name="document"),
]
