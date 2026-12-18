"""
Tests of the ASGI lifespan: the banner is logged and the environment checked on startup, the background services are
stopped on shutdown.
"""

import asyncio
import threading
from unittest import IsolatedAsyncioTestCase, mock

from channels.routing import ProtocolTypeRouter

from core import lifespan as lifespan_module
from core.lifespan import lifespan, stop_services


class LifespanTests(IsolatedAsyncioTestCase):
    """The lifespan protocol of uvicorn."""

    async def run_lifespan(self, *messages):
        """Run the lifespan with the given messages and return the messages sent back."""
        received: asyncio.Queue[dict[str, str]] = asyncio.Queue()
        for message in messages:
            received.put_nowait({"type": message})
        sent = []

        async def send(message):
            sent.append(message["type"])

        await lifespan({"type": "lifespan"}, received.get, send)
        return sent

    async def test_startup_and_shutdown(self):
        """Startup logs the banner and completes, shutdown completes after the services were stopped."""
        with (
            mock.patch.object(lifespan_module, "stop_services") as stop,
            mock.patch.object(lifespan_module, "log_banner") as banner,
            mock.patch.object(lifespan_module, "environment_errors", return_value={}),
            mock.patch.object(lifespan_module, "link_host_error", return_value=None),
            mock.patch.object(lifespan_module, "missing_sender_warning", return_value=None),
        ):
            sent = await self.run_lifespan("lifespan.startup", "lifespan.shutdown")
        banner.assert_called_once_with()
        stop.assert_awaited_once_with()
        self.assertEqual(sent, ["lifespan.startup.complete", "lifespan.shutdown.complete"])

    async def test_link_host_error(self):
        """Unsafe links in the emails are logged as an error, and the server starts anyway."""
        with (
            mock.patch.object(lifespan_module, "stop_services"),
            mock.patch.object(lifespan_module, "log_banner"),
            mock.patch.object(lifespan_module, "environment_errors", return_value={}),
            mock.patch.object(lifespan_module, "link_host_error", return_value="Set KRAKEN_BASE_URL."),
            mock.patch.object(lifespan_module, "missing_sender_warning", return_value=None),
            self.assertLogs("core.lifespan", "ERROR") as logs,
        ):
            sent = await self.run_lifespan("lifespan.startup", "lifespan.shutdown")
        self.assertEqual(sent, ["lifespan.startup.complete", "lifespan.shutdown.complete"])
        self.assertEqual(logs.output, ["ERROR:core.lifespan:Set KRAKEN_BASE_URL."])

    async def test_missing_sender_warning(self):
        """An SMTP server without a sender is logged as a warning, and the server starts anyway."""
        with (
            mock.patch.object(lifespan_module, "stop_services"),
            mock.patch.object(lifespan_module, "log_banner"),
            mock.patch.object(lifespan_module, "environment_errors", return_value={}),
            mock.patch.object(lifespan_module, "link_host_error", return_value=None),
            mock.patch.object(lifespan_module, "missing_sender_warning", return_value="Set SMTP_FROM."),
            self.assertLogs("core.lifespan", "WARNING") as logs,
        ):
            sent = await self.run_lifespan("lifespan.startup", "lifespan.shutdown")
        self.assertEqual(sent, ["lifespan.startup.complete", "lifespan.shutdown.complete"])
        self.assertEqual(logs.output, ["WARNING:core.lifespan:Set SMTP_FROM."])

    async def test_invalid_environment(self):
        """With an invalid host in the environment, the startup fails and names the variable."""
        errors = {"SMTP_HOST": "'bad host' is not a valid hostname or IP address, optionally with a port."}
        with (
            mock.patch.object(lifespan_module, "log_banner"),
            mock.patch.object(lifespan_module, "environment_errors", return_value=errors),
            self.assertLogs("core.lifespan", "CRITICAL") as logs,
        ):
            sent = await self.run_lifespan("lifespan.startup")
        self.assertEqual(sent, ["lifespan.startup.failed"])
        self.assertEqual(
            logs.output,
            [
                "CRITICAL:core.lifespan:Cannot start Kraken-WebUI: SMTP_HOST is invalid: 'bad host' is not a valid "
                "hostname or IP address, optionally with a port."
            ],
        )

    async def test_unknown_message(self):
        """Messages of later versions of the protocol are ignored."""
        with mock.patch.object(lifespan_module, "stop_services"):
            sent = await self.run_lifespan("lifespan.unknown", "lifespan.shutdown")
        self.assertEqual(sent, ["lifespan.shutdown.complete"])

    async def test_application(self):
        """The ASGI application routes the lifespan scope here, so uvicorn finds it supported."""
        from config.asgi import application  # pylint: disable=import-outside-toplevel

        router = application.app  # Inside UrlPrefixMiddleware
        assert isinstance(router, ProtocolTypeRouter)
        self.assertIs(router.application_mapping["lifespan"], lifespan)


class StopServicesTests(IsolatedAsyncioTestCase):
    """stop_services stops every service."""

    def test_services(self):
        """The MQTT listener, the watcher, the monitor and the pool are stopped, in this order."""
        self.assertEqual(
            [stop for _, stop in lifespan_module.SERVICES],
            [
                lifespan_module.stop_listener,
                lifespan_module.stop_watcher,
                lifespan_module.stop_monitor,
                lifespan_module._close_pool,  # pylint: disable=protected-access
            ],
        )

    async def test_close_pool(self):
        """The pool is closed in a thread: closing it waits for the connections."""
        loop_thread = threading.get_ident()
        with mock.patch.object(lifespan_module, "reset_pool") as reset:
            reset.side_effect = lambda: self.assertNotEqual(threading.get_ident(), loop_thread)
            await lifespan_module._close_pool()  # pylint: disable=protected-access
        reset.assert_called_once_with()

    async def test_failure(self):
        """A service that fails to stop is logged, the others are stopped anyway."""
        failing = mock.AsyncMock(side_effect=RuntimeError("broken"))
        other = mock.AsyncMock()
        services = (("failing service", failing), ("other service", other))
        with mock.patch.object(lifespan_module, "SERVICES", services), self.assertLogs("core.lifespan") as logs:
            await stop_services()
        other.assert_awaited_once_with()
        self.assertIn("Failed to stop the failing service", logs.output[0])
