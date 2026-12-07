"""Tests of ending the Server-Sent Events streams when the server shuts down."""

import asyncio
import signal
import threading
from unittest import mock

from django.test import SimpleTestCase

from core import shutdown
from core.shutdown import install_shutdown_handlers
from core.subscription import BufferedSubscription, close_all_subscriptions


class FakeHub:
    """A hub that records the subscriptions removed."""

    def __init__(self):
        self.removed = []

    def unsubscribe(self, subscription):
        """Record the subscription."""
        self.removed.append(subscription)


class CloseAllSubscriptionsTests(SimpleTestCase):
    """Closing the open subscriptions of all hubs."""

    async def test_all_open_subscriptions_are_closed(self):
        """Open subscriptions are closed and their consumers woken up. Closed ones are not closed again."""
        hub = FakeHub()
        first: BufferedSubscription[object] = BufferedSubscription(hub)
        second: BufferedSubscription[object] = BufferedSubscription(hub)
        closed: BufferedSubscription[object] = BufferedSubscription(hub)
        closed.close()
        waiting = asyncio.create_task(first.wait())
        await asyncio.sleep(0)
        close_all_subscriptions()
        self.assertTrue(await asyncio.wait_for(waiting, timeout=1))
        self.assertTrue(first.closed and second.closed)
        self.assertCountEqual(hub.removed, [closed, first, second])
        close_all_subscriptions()  # Nothing is left to close
        self.assertEqual(len(hub.removed), 3)

    async def test_later_subscriptions_are_closed(self):
        """Once the server shuts down, subscriptions in its event loop are closed when they are created."""
        hub = FakeHub()
        close_all_subscriptions()
        late: BufferedSubscription[object] = BufferedSubscription(hub)
        self.assertTrue(late.closed)
        self.assertTrue(await asyncio.wait_for(late.wait(), timeout=1))
        self.assertEqual(hub.removed, [late])

    def test_other_loops_are_not_affected(self):
        """Closing without a running event loop, e.g. from a signal handler of a process without a server, or in
        another event loop leaves new subscriptions open."""
        close_all_subscriptions()
        asyncio.run(self.close_in_new_loop())

        async def subscribe():
            return BufferedSubscription(FakeHub())

        self.assertFalse(asyncio.run(subscribe()).closed)

    @staticmethod
    async def close_in_new_loop():
        """Close the subscriptions from an event loop of its own."""
        close_all_subscriptions()


class InstallShutdownHandlersTests(SimpleTestCase):
    """Wrapping the signal handlers of the server."""

    def setUp(self):
        self.original = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, self.original)
        self.calls = []

    def server_handler(self, signum, frame):
        """The signal handler of the server."""
        self.calls.append((signum, frame))

    def test_the_handler_of_the_server_is_wrapped_once(self):
        """The handler closes the subscriptions, then calls the handler of the server. Wrapping twice is a no-op."""
        signal.signal(signal.SIGTERM, self.server_handler)
        self.assertEqual(install_shutdown_handlers([signal.SIGTERM]), [signal.SIGTERM])
        handler = signal.getsignal(signal.SIGTERM)
        self.assertEqual(install_shutdown_handlers([signal.SIGTERM]), [])
        self.assertIs(signal.getsignal(signal.SIGTERM), handler)

        subscription: BufferedSubscription[object] = BufferedSubscription(FakeHub())
        assert callable(handler)
        handler(signal.SIGTERM, None)  # Without a running event loop, the subscriptions are closed at once
        self.assertTrue(subscription.closed)
        self.assertEqual(self.calls, [(signal.SIGTERM, None)])

    async def test_the_event_loop_closes_the_subscriptions(self):
        """A signal may interrupt the event loop anywhere, so the loop closes the subscriptions itself."""
        # Async tests run outside the main thread, where no signal handler can be installed: call the wrapper directly
        handler = shutdown._wrap(self.server_handler)  # pylint: disable=protected-access
        subscription: BufferedSubscription[object] = BufferedSubscription(FakeHub())
        handler(signal.SIGTERM, None)
        self.assertFalse(subscription.closed)
        self.assertEqual(len(self.calls), 1)  # The server starts its shutdown at once
        await asyncio.sleep(0)
        self.assertTrue(subscription.closed)

    def test_the_default_handlers_are_kept(self):
        """Without a server, e.g. in the tests, the default handlers are not changed."""
        for handler in (signal.SIG_DFL, signal.SIG_IGN, signal.default_int_handler):
            with self.subTest(handler=handler):
                signal.signal(signal.SIGTERM, handler)
                self.assertEqual(install_shutdown_handlers([signal.SIGTERM]), [])
                self.assertIs(signal.getsignal(signal.SIGTERM), handler)

    def test_only_the_main_thread_installs_handlers(self):
        """Signal handlers can only be installed by the main thread."""
        result = []
        thread = threading.Thread(target=lambda: result.append(install_shutdown_handlers()))
        thread.start()
        thread.join()
        self.assertEqual(result, [[]])

    def test_the_default_signals(self):
        """uvicorn shuts down on SIGINT and SIGTERM."""
        self.assertEqual(shutdown.SHUTDOWN_SIGNALS, (signal.SIGINT, signal.SIGTERM))
        with mock.patch.object(shutdown.signal, "getsignal", return_value=signal.SIG_DFL) as getsignal:
            install_shutdown_handlers()
        self.assertEqual([call.args[0] for call in getsignal.call_args_list], [signal.SIGINT, signal.SIGTERM])
