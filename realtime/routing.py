"""WebSocket URLs of the realtime app, routed in :mod:`config.asgi`."""

from django.urls import URLPattern, path

from realtime.consumers import LiveConsumer

websocket_urlpatterns: list[URLPattern] = [
    path("ws/live/", LiveConsumer.as_asgi(), name="live_socket"),
]
