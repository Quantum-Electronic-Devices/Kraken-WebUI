"""
A test client for WebSocket connections to an ASGI application.

It does what ``channels.testing.WebsocketCommunicator`` does for these tests, without importing ``channels.testing``,
which needs the Daphne server (and Twisted) for its live server test case.
"""

import json

from asgiref.testing import ApplicationCommunicator


class WebsocketCommunicator(ApplicationCommunicator):
    """
    Run an ASGI application for one WebSocket connection.

    Parameters
    ----------
    application: callable
        The ASGI application.
    path: str
        The path of the connection.
    headers: list of tuple of bytes, default=()
        The headers of the handshake, e.g. ``(b"origin", b"http://localhost")``.
    root_path: str, default=""
        The root path the server sets, e.g. ``/kraken`` for ``uvicorn --root-path /kraken``.
    """

    def __init__(self, application, path, headers=(), root_path=""):
        self.scope = {
            "type": "websocket",
            "path": path,
            "root_path": root_path,
            "query_string": b"",
            "headers": list(headers),
        }
        super().__init__(application, self.scope)

    async def connect(self, timeout=1):
        """Open the connection. Returns True if it was accepted, False if it was refused."""
        await self.send_input({"type": "websocket.connect"})
        return (await self.receive_output(timeout))["type"] == "websocket.accept"

    async def send_to(self, text_data=None, bytes_data=None):
        """Send a text or binary frame."""
        if text_data is not None:
            await self.send_input({"type": "websocket.receive", "text": text_data})
        else:
            await self.send_input({"type": "websocket.receive", "bytes": bytes_data})

    async def send_json_to(self, data):
        """Send JSON as a text frame."""
        await self.send_to(text_data=json.dumps(data))

    async def receive_json_from(self, timeout=1):
        """Receive a text frame and decode its JSON."""
        message = await self.receive_output(timeout)
        assert message["type"] == "websocket.send", message
        return json.loads(message["text"])

    async def disconnect(self, code=1000, timeout=1):
        """Close the connection from the browser's end and wait until the application has finished."""
        await self.send_input({"type": "websocket.disconnect", "code": code})
        await self.wait(timeout)
