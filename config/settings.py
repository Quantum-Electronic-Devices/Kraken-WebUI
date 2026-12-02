"""Django settings for the Kraken web interface."""

import sys
from pathlib import Path

from django.core.management.utils import get_random_secret_key
from django.utils.csp import CSP

from config.env import env_bool, env_list, load_secret

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = env_bool("DJANGO_DEBUG", False)

# Sessions are signed with this key. Without a fixed key every restart logs out all users.
SECRET_KEY = load_secret("DJANGO_SECRET_KEY") or get_random_secret_key()

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "core",
    "configdb",
    "topology",
    "realtime",
    "web",
    "service",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "service.context_processors.user_role",
            ],
        },
    },
]

# The web interface is served via ASGI, because the live data is streamed to the browser (Server-Sent Events).
ASGI_APPLICATION = "config.asgi.application"

# The Django database only holds the user accounts and sessions of the web interface. The sensor configuration lives
# in the MongoDB of the Kraken sensor daemon (see KRAKEN_CONFIG_DATABASE below).
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": Path(load_secret("DJANGO_DATABASE_PATH") or BASE_DIR / "data" / "webui.sqlite3"),
    },
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "login"

# The sensor configuration database of the Kraken sensor daemon. Same variable names as the daemon.
# KRAKEN_CONFIG_DATABASE and KRAKEN_MQTT are the environment/default layer only: administrators can override every
# setting that is not given explicitly in the environment on the admin settings page. The code reads the effective
# values through service.effective, never these dicts directly.
KRAKEN_CONFIG_DATABASE = {
    "host": load_secret("SENSORS_DATABASE_HOST", "mongodb://localhost:27017"),
    "username": load_secret("SENSORS_DATABASE_USERNAME"),
    "password": load_secret("SENSORS_DATABASE_PASSWORD"),
    "database": load_secret("SENSORS_DATABASE_NAME", "sensor_config"),
    # Server selection timeout in seconds
    "timeout": float(load_secret("SENSORS_DATABASE_TIMEOUT", "2.0") or 2.0),
}

# The MQTT broker the Kraken sensor daemon publishes to. Same variable names as the daemon.
KRAKEN_MQTT = {
    "hosts": load_secret("MQTT_HOST", "localhost"),
    "username": load_secret("MQTT_CLIENT_USER"),
    "password": load_secret("MQTT_CLIENT_PASSWORD"),
    # The daemon publishes to the topic configured per sensor, so by default everything is subscribed.
    "topics": env_list("MQTT_SUBSCRIBE_TOPICS", "#"),
    # Number of data points kept per channel, so that a freshly opened plot is not empty.
    "history_size": int(load_secret("REALTIME_HISTORY_SIZE", "1000") or 1000),
}

# The web interface itself. Both can be overridden on the admin settings page, unless given in the environment.
# Lifetime of a login with "keep me signed in". Without it, the session ends when the browser is closed.
SESSION_DAYS = int(load_secret("DJANGO_SESSION_DAYS", "14") or 14)
LOG_LEVEL = (load_secret("LOG_LEVEL", "INFO") or "INFO").strip().upper()
KRAKEN_WEB = {"session_days": SESSION_DAYS, "log_level": LOG_LEVEL}
SESSION_COOKIE_AGE = SESSION_DAYS * 24 * 60 * 60

LANGUAGE_CODE = "en"
TIME_ZONE = load_secret("TZ", "UTC") or "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            # The test runner must not depend on a prior collectstatic run (hashed manifest).
            if DEBUG or sys.argv[1:2] == ["test"]
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    # The environment/default layer; a level set on the admin settings page is applied by service.apply.
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
}

# Security
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_SECURE = env_bool("DJANGO_SECURE_COOKIES", not DEBUG)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SESSION_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"

SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "font-src": [CSP.SELF],
    # fetch() of the JSON API and the EventSource of the live data stream
    "connect-src": [CSP.SELF],
    "base-uri": [CSP.SELF],
    "object-src": [CSP.NONE],
    "form-action": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
}
