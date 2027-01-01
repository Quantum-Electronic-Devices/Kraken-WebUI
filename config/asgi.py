"""
ASGI entry point of the Kraken web interface.

HTTP requests go to Django. WebSocket connections (the live state pushed to the pages, see :mod:`realtime.consumers`)
go to Django Channels: they must come from a page of the web interface itself (see :mod:`core.origin`), and the session
cookie gives the user, as for HTTP requests. No channel layer is needed: the live state and all connections live in this
one process.
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Set up Django before anything imports the models, e.g. the authentication of the WebSocket connections.
django_application = get_asgi_application()

# pylint: disable=wrong-import-position
from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402

from core.bodylimit import limit_request_body  # noqa: E402
from core.coredump import disable_core_dumps  # noqa: E402
from core.lifespan import lifespan  # noqa: E402
from core.origin import SameOriginValidator  # noqa: E402
from core.urlprefix import UrlPrefixMiddleware  # noqa: E402
from realtime.routing import websocket_urlpatterns  # noqa: E402
from service.apply import apply_startup_settings  # noqa: E402

# Served from a sub-path (KRAKEN_URL_PREFIX), every path starts with it, whether the proxy strips it or not
application = UrlPrefixMiddleware(
    ProtocolTypeRouter(
        {
            # Request bodies larger than core.bodylimit allows are refused before Django spools them to disk
            "http": limit_request_body(django_application),
            "websocket": SameOriginValidator(AuthMiddlewareStack(URLRouter(websocket_urlpatterns))),
            # Stops the background services on shutdown, see core.lifespan
            "lifespan": lifespan,
        }
    )
)

# The memory of the server holds passwords
disable_core_dumps()

# The apps are ready now: apply the log level stored on the admin settings page.
apply_startup_settings()
