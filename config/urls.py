"""URL configuration of the Kraken web interface."""

from django.contrib.auth.views import LogoutView
from django.urls import include, path

from core.views import health_check
from web import password_reset
from web.views import confirm_email, login, login_params, profile, profile_api, profile_confirmation

# Unknown pages get a page like the other pages, unknown API endpoints a JSON error
handler404 = "core.api.page_not_found"

urlpatterns = [
    path("health/", health_check, name="health_check"),
    path("accounts/login/", login, name="login"),
    path("accounts/login/params/", login_params, name="login-params"),
    path("accounts/logout/", LogoutView.as_view(), name="logout"),
    path("accounts/profile/", profile, name="profile"),
    path("accounts/confirm-email/<str:token>/", confirm_email, name="confirm-email"),
    path("accounts/password-reset/", password_reset.password_reset, name="password-reset"),
    path("accounts/password-reset/sent/", password_reset.password_reset_done, name="password-reset-done"),
    path(
        "accounts/reset/<uidb64>/<token>/",
        password_reset.PasswordResetConfirmView.as_view(),
        name="password-reset-confirm",
    ),
    path("accounts/reset/done/", password_reset.PasswordResetCompleteView.as_view(), name="password-reset-complete"),
    path("api/profile/", profile_api, name="profile-api"),
    path("api/profile/confirmation/", profile_confirmation, name="profile-confirmation"),
    path("api/config/", include("configdb.urls")),
    path("api/topology/", include("topology.urls")),
    path("api/live/", include("realtime.urls")),
    path("api/service/", include("service.urls")),
    path("", include("web.urls")),
]
