"""URL configuration of the Kraken web interface."""

from django.contrib.auth.views import LogoutView
from django.urls import include, path

from core.views import health_check
from web.views import LoginView, profile, profile_api

urlpatterns = [
    path("health/", health_check, name="health_check"),
    path("accounts/login/", LoginView.as_view(), name="login"),
    path("accounts/logout/", LogoutView.as_view(), name="logout"),
    path("accounts/profile/", profile, name="profile"),
    path("api/profile/", profile_api, name="profile-api"),
    path("api/config/", include("configdb.urls")),
    path("api/topology/", include("topology.urls")),
    path("api/live/", include("realtime.urls")),
    path("api/service/", include("service.urls")),
    path("", include("web.urls")),
]
