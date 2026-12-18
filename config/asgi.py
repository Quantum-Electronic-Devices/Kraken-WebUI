"""
ASGI entry point of the Kraken web interface.

HTTP requests go to Django. WebSocket connections (the live state pushed to the pages, see :mod:`realtime.consumers`)
go to Django Channels: their origin must be one of the ``ALLOWED_HOSTS``, and the session cookie gives the user, as for
HTTP requests. No channel layer is needed: the live state and all connections live in this one process.
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Set up Django before anything imports the models, e.g. the authentication of the WebSocket connections.
django_application = get_asgi_application()

# pylint: disable=wrong-import-position
from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.security.websocket import AllowedHostsOriginValidator  # noqa: E402

from core.bodylimit import limit_request_body  # noqa: E402
from core.lifespan import lifespan  # noqa: E402
from core.urlprefix import UrlPrefixMiddleware  # noqa: E402
from realtime.routing import websocket_urlpatterns  # noqa: E402
from service.apply import apply_startup_settings  # noqa: E402

# Served from a sub-path (KRAKEN_URL_PREFIX), every path starts with it, whether the proxy strips it or not
application = UrlPrefixMiddleware(
    ProtocolTypeRouter(
        {
            # Request bodies larger than DATA_UPLOAD_MAX_MEMORY_SIZE are refused before Django spools them to disk
            "http": limit_request_body(django_application),
            "websocket": AllowedHostsOriginValidator(AuthMiddlewareStack(URLRouter(websocket_urlpatterns))),
            # Stops the background services on shutdown, see core.lifespan
            "lifespan": lifespan,
        }
    )
)

# The apps are ready now: apply the log level stored on the admin settings page.
apply_startup_settings()
