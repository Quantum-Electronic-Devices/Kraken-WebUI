"""Tests of the origin check of the WebSocket connections (core.origin)."""

from django.test import SimpleTestCase, override_settings

from core.origin import SameOriginValidator, is_same_origin
from realtime.tests.communicator import WebsocketCommunicator


def scope(origin=None, host="kraken.example.com"):
    """The scope of a handshake with these headers."""
    headers = [(b"Origin", origin.encode())] if origin is not None else []
    if host is not None:
        headers.append((b"host", host.encode()))
    return {"type": "websocket", "headers": headers}


@override_settings(ALLOWED_HOSTS=["kraken.example.com", ".lab.example.com"], CSRF_TRUSTED_ORIGINS=[], DEBUG=False)
class SameOriginTests(SimpleTestCase):
    """A handshake must come from a page of the web interface itself."""

    def test_same_origin(self):
        """The host and port of the origin are those of the request; the scheme and the case do not matter."""
        self.assertTrue(is_same_origin(scope("https://kraken.example.com")))
        self.assertTrue(is_same_origin(scope("http://Kraken.Example.com")))
        self.assertTrue(is_same_origin(scope("http://kraken.example.com:8000", "kraken.example.com:8000")))
        self.assertTrue(is_same_origin(scope("https://a.lab.example.com", "a.lab.example.com")))

    def test_other_origins(self):
        """Another site, another port of the host, another subdomain of an allowed domain, or no origin at all."""
        for origin, host in (
            ("https://evil.example.org", "kraken.example.com"),
            ("http://kraken.example.com:3000", "kraken.example.com:8000"),
            ("http://kraken.example.com:3000", "kraken.example.com"),
            ("https://b.lab.example.com", "a.lab.example.com"),
            ("https://kraken.example.com", None),
            ("null", "kraken.example.com"),
            ("", "kraken.example.com"),
            (None, "kraken.example.com"),
        ):
            with self.subTest(origin=origin, host=host):
                self.assertFalse(is_same_origin(scope(origin, host)))

    def test_host_must_be_allowed(self):
        """A forged host that equals the origin does not help: the host must be one of the ALLOWED_HOSTS."""
        self.assertFalse(is_same_origin(scope("https://evil.example.org", "evil.example.org")))
        with override_settings(ALLOWED_HOSTS=[]):
            self.assertFalse(is_same_origin(scope("http://localhost:8000", "localhost:8000")))
            with override_settings(DEBUG=True):  # Like Django: localhost in debug mode
                self.assertTrue(is_same_origin(scope("http://localhost:8000", "localhost:8000")))
                self.assertFalse(is_same_origin(scope("https://kraken.example.com")))

    @override_settings(CSRF_TRUSTED_ORIGINS=["https://public.example.com", "https://*.cloud.example.com"])
    def test_trusted_origins(self):
        """Behind a reverse proxy that changes the host, the origin is one of the CSRF_TRUSTED_ORIGINS."""
        self.assertTrue(is_same_origin(scope("https://public.example.com", "internal:8000")))
        self.assertTrue(is_same_origin(scope("https://kraken.cloud.example.com", "internal:8000")))
        self.assertFalse(is_same_origin(scope("http://public.example.com", "internal:8000")))
        self.assertFalse(is_same_origin(scope("http://kraken.cloud.example.com", "internal:8000")))
        self.assertFalse(is_same_origin(scope("https://public.example.com:8443", "internal:8000")))

    async def test_validator(self):
        """Only a connection from the same origin reaches the application; another one is refused."""
        seen = []

        async def application(scope, receive, send):  # pylint: disable=redefined-outer-name
            seen.append(scope)
            await receive()
            await send({"type": "websocket.accept"})

        for origin, accepted in ((b"https://kraken.example.com", True), (b"https://kraken.example.com:3000", False)):
            headers = [(b"origin", origin), (b"host", b"kraken.example.com")]
            communicator = WebsocketCommunicator(SameOriginValidator(application), "/ws/live/", headers)
            self.assertEqual(await communicator.connect(), accepted)
            await communicator.disconnect()
        self.assertEqual(len(seen), 1)
