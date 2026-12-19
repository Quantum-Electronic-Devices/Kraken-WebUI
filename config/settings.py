"""Django settings for the Kraken web interface."""

import os
import sys
from pathlib import Path

from django.core.management.utils import get_random_secret_key
from django.utils.csp import CSP

from config.env import env, optional_text, text, variable_source
from core.urlprefix import url_prefix

BASE_DIR = Path(__file__).resolve().parent.parent

# An optional .env file next to manage.py, e.g. for local development. Variables that are already set in the
# environment take precedence over the file. Values from the file count as environment variables, so they lock the
# corresponding fields on the admin settings page.
# The variables of the environment itself, so that the startup log can tell where DJANGO_DEBUG came from
ENVIRONMENT_VARIABLES = frozenset(os.environ)
env.read_env(BASE_DIR / ".env")

DEBUG = env.bool("DJANGO_DEBUG", default=False)
# Where DJANGO_DEBUG is set, see core.banner. Only used in debug mode, which needs the variable.
DEBUG_SOURCE = variable_source("DJANGO_DEBUG", ENVIRONMENT_VARIABLES)
# The error pages of debug mode also hide the passwords in connection strings, e.g. in CONFIG_DATABASE_HOST
DEFAULT_EXCEPTION_REPORTER_FILTER = "core.reporting.UrlCredentialsFilter"

# Sessions are signed with this key. Without a fixed key every restart logs out all users.
SECRET_KEY = env("DJANGO_SECRET_KEY", cast=text, default=None) or get_random_secret_key()

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", cast=str.strip, default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", cast=str.strip, default=[])
# The sub-path the web interface is served from behind a reverse proxy, e.g. /kraken for https://example.com/kraken/.
# The links, redirects and static files start with it, and the proxy may forward the full path or strip the sub-path,
# see core.urlprefix.
FORCE_SCRIPT_NAME = env("KRAKEN_URL_PREFIX", cast=url_prefix, default="") or None

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "servestatic.runserver_nostatic",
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
    # Serves the static files with their own conditional and range requests, so it must come before GZipMiddleware:
    # a gzipped 304 or 206 response breaks its Content-Length and Content-Range
    "servestatic.middleware.ServeStaticMiddleware",
    # Compresses the responses, e.g. the schema of the configuration with the functions of all device types
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "core.middleware.NeverCacheMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # After the authentication: answers an unknown address of a visitor like a known one (no sitemap for visitors)
    "core.middleware.HiddenSitemapMiddleware",
    # After the authentication: keeps a user who must change the password on the profile page
    "core.middleware.PasswordChangeMiddleware",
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
                "service.context_processors.password_change",
                "realtime.context_processors.mqtt_status",
                "realtime.context_processors.data_db_status",
                "realtime.context_processors.config_db_status",
            ],
        },
    },
]

# The web interface is served via ASGI, because the live data is pushed to the browser over a WebSocket.
ASGI_APPLICATION = "config.asgi.application"

# The Django database only holds the user accounts and sessions of the web interface. The sensor configuration lives
# in the MongoDB of the Kraken sensor daemon (see KRAKEN_CONFIG_DATABASE below).
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": Path(env("DJANGO_DATABASE_PATH", cast=text, default=str(BASE_DIR / "data" / "webui.sqlite3"))),
    },
}

# Passwords are hashed with Argon2. The other hashers only check existing PBKDF2 hashes: Django rehashes a password with
# Argon2 when its user signs in.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
# The users are keyed by a UUID; the username is only the name to sign in with, see service.models.User.
AUTH_USER_MODEL = "service.User"
# Users sign in with their username or their email address, see service.backends.
AUTHENTICATION_BACKENDS = ["service.backends.UsernameOrEmailBackend"]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "web:topology"
LOGOUT_REDIRECT_URL = "login"
# The links that set a new password are valid for 30 minutes, see web.password_reset
PASSWORD_RESET_TIMEOUT = 30 * 60

# The sensor configuration database of the Kraken sensor daemon. Same variable names as the daemon.
# KRAKEN_CONFIG_DATABASE and KRAKEN_MQTT are the environment/default layer only: administrators can override every
# setting that is not given explicitly in the environment on the admin settings page. The code reads the effective
# values through service.effective, never these dicts directly.
KRAKEN_CONFIG_DATABASE = {
    "host": env("CONFIG_DATABASE_HOST", cast=text, default="mongodb://localhost:27017"),
    "username": env("CONFIG_DATABASE_USER", cast=optional_text, default=None),
    "password": env("CONFIG_DATABASE_PASSWORD", cast=optional_text, default=None),
    "database": env("CONFIG_DATABASE_NAME", cast=text, default="sensor_config"),
    # Server selection timeout in seconds
    "timeout": env.float("CONFIG_DATABASE_TIMEOUT", default=2.0),
}

# The MQTT broker the Kraken sensor daemon publishes to. Same variable names as the daemon.
KRAKEN_MQTT = {
    "hosts": env("MQTT_HOST", cast=text, default="localhost"),
    "username": env("MQTT_CLIENT_USER", cast=optional_text, default=None),
    "password": env("MQTT_CLIENT_PASSWORD", cast=optional_text, default=None),
    # The daemon publishes to the topic configured per sensor, so by default everything is subscribed.
    # Empty entries (e.g. of a trailing comma) are dropped, like on the settings page.
    "topics": [topic for topic in env.list("MQTT_SUBSCRIBE_TOPICS", cast=str.strip, default=["#"]) if topic],
    # Number of data points kept per channel, so that a freshly opened plot is not empty.
    "history_size": env.int("REALTIME_HISTORY_SIZE", default=1000),
}

# The sensor data database (PostgreSQL). Its table "sensors" holds a row for every channel of a sensor: whether its data
# is stored and its label, see configdb.datadb. Without a host, sensors cannot be configured to store their data.
KRAKEN_DATA_DATABASE = {
    # hostname or hostname:port (the default port is 5432), or a URL postgres://user:password@host:port/dbname,
    # see service.postgres.
    "host": env("DATABASE_HOST", cast=optional_text, default=None),
    "username": env("DATABASE_USER", cast=optional_text, default=None),
    "password": env("DATABASE_PASSWORD", cast=optional_text, default=None),
    "database": env("DATABASE_NAME", cast=text, default="sensors"),
    # Timeout of the connection and of every statement in seconds.
    "timeout": env.float("DATABASE_TIMEOUT", default=5.0),
}

# The web interface itself. Both can be overridden on the admin settings page, unless given in the environment.
# Lifetime of a login with "keep me signed in". Without it, the session ends when the browser is closed.
SESSION_DAYS = env.int("DJANGO_SESSION_DAYS", default=14)
LOG_LEVEL = env.str("LOG_LEVEL", default="INFO").strip().upper()
KRAKEN_WEB = {"session_days": SESSION_DAYS, "log_level": LOG_LEVEL}
SESSION_COOKIE_AGE = SESSION_DAYS * 24 * 60 * 60

# The SMTP server that sends the emails, e.g. the links to confirm an email address (see service.mail). Every setting
# can be overridden on the admin settings page, unless given in the environment. Without a host and a sender, Kraken
# sends no emails.
KRAKEN_EMAIL = {
    # A URL whose scheme selects the encryption: smtp://, smtp+tls:// or smtp+ssl://, see service.smtp_url
    "host": env("SMTP_HOST", cast=optional_text, default=None),
    "username": env("SMTP_HOST_USER", cast=optional_text, default=None),
    "password": env("SMTP_HOST_PASSWORD", cast=optional_text, default=None),
    # e.g. "Kraken <kraken@example.com>"
    "sender": env("SMTP_FROM", cast=optional_text, default=None),
    "timeout": env.float("SMTP_TIMEOUT", default=10.0),
}
# The address of the web interface as the users open it, e.g. https://kraken.example.com or, with KRAKEN_URL_PREFIX,
# https://example.com/kraken, for the links in emails.
# Without it, the links use the host of the request, which is checked against ALLOWED_HOSTS. Set it behind a reverse
# proxy that changes the host or the scheme.
KRAKEN_BASE_URL = env("KRAKEN_BASE_URL", cast=optional_text, default=None)

LANGUAGE_CODE = "en"
TIME_ZONE = env.str("TZ", default="UTC")
USE_I18N = True
USE_TZ = True

# Absolute and with the sub-path: Django adds the script prefix to a relative STATIC_URL only on its first use and keeps
# it, and under uvicorn (django.core.asgi.get_asgi_application, which sets no script prefix) that first use, e.g. by
# ServeStatic when the middleware is loaded, comes before any request, so it would always be "/static/".
STATIC_URL = f"{FORCE_SCRIPT_NAME or ''}/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# Set by "python manage.py serve --reload" for the server it starts (see core.management.commands.serve): like in
# debug mode, the static files are served from the source tree, so new and changed files work without collectstatic.
SERVE_RELOAD = env.bool("KRAKEN_SERVE_RELOAD", default=False)
# Without collectstatic: debug mode, serve --reload and the test runner, which must not depend on a prior collectstatic
# run (hashed manifest)
STATIC_FROM_SOURCE = DEBUG or SERVE_RELOAD or sys.argv[1:2] == ["test"]
# ServeStatic looks the files up in the source tree on every request, instead of once in STATIC_ROOT
SERVESTATIC_AUTOREFRESH = SERVESTATIC_USE_FINDERS = DEBUG or SERVE_RELOAD

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if STATIC_FROM_SOURCE
            else "core.storage.StaticFilesStorage"
        ),
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Sets up LOGGING and removes Django's own console handler, which would log Django's messages twice in debug mode
LOGGING_CONFIG = "core.logformat.configure"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    # The messages of the application look like those of uvicorn ("INFO:     message")
    "formatters": {"level_prefix": {"()": "core.logformat.LevelPrefixFormatter"}},
    "filters": {
        "rejected_host": {"()": "core.logformat.RejectedHostFilter"},
        "request_client": {"()": "core.logformat.RequestClientFilter"},
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "level_prefix"}},
    # A request for a host name that is not allowed is a warning without the traceback, see RejectedHostFilter. The
    # messages about a request name the user and the address of the client, see RequestClientFilter.
    "loggers": {
        "django.security.DisallowedHost": {"filters": ["rejected_host", "request_client"]},
        "django.request": {"filters": ["request_client"]},
        "django.security.csrf": {"filters": ["request_client"]},
    },
    # The environment/default layer; a level set on the admin settings page is applied by service.apply.
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
}

# The tests keep the log messages out of their output
TEST_RUNNER = "core.testrunner.QuietTestRunner"

# Security
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_SECURE = env.bool("DJANGO_SECURE_COOKIES", default=not DEBUG)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SESSION_COOKIE_HTTPONLY = True
# Own cookie names. Browsers share cookies between all ports of a host, so another Django site on the same host (e.g.
# on localhost during development) would otherwise overwrite the session or shadow the CSRF token, and every API
# request that changes something would fail with 403.
SESSION_COOKIE_NAME = "kraken_sessionid"
CSRF_COOKIE_NAME = "kraken_csrftoken"
# API requests get a JSON error with the reason instead of Django's HTML page.
CSRF_FAILURE_VIEW = "core.api.csrf_failure"
X_FRAME_OPTIONS = "DENY"

SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "font-src": [CSP.SELF],
    # fetch() of the JSON API and the WebSocket of the live state and the live data ('self' includes ws: and wss: of
    # the same host in current browsers)
    "connect-src": [CSP.SELF],
    "base-uri": [CSP.SELF],
    "object-src": [CSP.NONE],
    "form-action": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
}
