"""
A simple rate limit in memory, and all the limits of the web interface, so that they can be seen and changed in one
place.

The hits are counted per process and start over when the web interface is restarted, which is good enough for its
single process: the limits keep somebody from flooding a mailbox or the SMTP server and from guessing a password.
"""

import asyncio
import math
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable


class RateLimit:
    """
    At most `limit` hits per key within `window` seconds (a sliding window).

    Parameters
    ----------
    limit: int
        The number of hits allowed per window.
    window: float
        The length of the window in seconds.
    clock: callable, default=time.monotonic
        Returns the current time in seconds.
    """

    def __init__(self, limit: int, window: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """
        Count a hit of `key`, if allowed.

        Returns
        -------
        bool
            True if the hit is allowed (and counted), False if the limit is reached.
        """
        now = self._clock()
        with self._lock:
            # Forget the keys whose hits are all outside the window, so that the dict does not grow without bound
            for other in [other for other, hits in self._hits.items() if hits[-1] <= now - self.window]:
                del self._hits[other]
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        """Forget all hits, e.g. between tests."""
        with self._lock:
            self._hits.clear()


class StallGate:
    """
    Let a caller pass at most once per `interval` seconds per key, by stalling it instead of refusing it (an asyncio
    gate, for async views: the waiting blocks no other request).

    A caller waits until `interval` seconds after the last caller that passed with any of its keys. While it waits, a
    newer caller with one of its keys replaces it: the older one is dropped, so of a burst only the latest caller
    passes, at most `interval` seconds after the previous one. Like :class:`RateLimit`, the gate is kept in memory per
    process, and it must be used from one event loop.

    Parameters
    ----------
    interval: float
        The minimum time in seconds between two callers that pass with the same key.
    clock: callable, default=time.monotonic
        Returns the current time in seconds.
    sleep: callable, default=asyncio.sleep
        Waits the given number of seconds.
    """

    def __init__(
        self,
        interval: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._passed: dict[str, float] = {}  # key -> when the last caller with it passed
        self._waiting: dict[str, object] = {}  # key -> the token of the latest caller with it

    async def wait(self, *keys: str) -> float | None:
        """
        Wait until the caller may pass with `keys`.

        Returns
        -------
        float or None
            The seconds waited (0 if none) once the caller passed, or None if a newer caller with one of the keys
            replaced it while it waited.
        """
        token = object()
        for key in keys:
            self._waiting[key] = token
        start = now = self._clock()
        try:
            while True:
                if any(self._waiting.get(key) is not token for key in keys):
                    return None  # Replaced by a newer caller
                ready = max((self._passed.get(key, -math.inf) + self.interval for key in keys), default=now)
                if ready <= now:
                    break
                await self._sleep(ready - now)
                now = self._clock()
        finally:
            # Give up the keys that are still this caller's, however it leaves: passed, replaced, or cancelled while it
            # waited, e.g. because the client closed the connection. A key that stayed would never be forgotten.
            for key in keys:
                if self._waiting.get(key) is token:
                    del self._waiting[key]
        # Forget the keys whose last caller passed long ago, so that the dict does not grow without bound
        for key in [key for key, passed in self._passed.items() if passed <= now - self.interval]:
            del self._passed[key]
        for key in keys:
            self._passed[key] = now
        return now - start

    def reset(self) -> None:
        """Forget all callers, e.g. between tests."""
        self._passed.clear()
        self._waiting.clear()


# The emails sent to one address per hour: confirmation links (service.verification) and password resets
# (web.password_reset). Keeps somebody from flooding a mailbox.
MAILS_PER_ADDRESS = RateLimit(3, 60 * 60)
# The confirmation links mailed for one user per hour, to all addresses the user enters (service.verification): the user
# chooses where they go, so without it the web interface would mail as many strangers as the user enters addresses
CONFIRMATIONS_PER_USER = RateLimit(5, 60 * 60)
# The new email addresses a user may try per hour on the profile (web.forms): the answer tells whether an address is
# used by another user, so the limit keeps a user from testing a list of addresses
EMAIL_CHANGES_PER_USER = RateLimit(3, 60 * 60)
# The password reset links a client (IP address) may ask for per hour (web.password_reset)
PASSWORD_RESETS_PER_IP = RateLimit(3, 60 * 60)
# The sign-in attempts, per client address and per account (web.views.login): one per second, so that passwords
# cannot be guessed fast. The username and the email address of an account share its limit; a name of no account has
# its own. A faster attempt waits instead of being refused, and of a burst only the latest is checked.
LOGIN_ATTEMPTS = StallGate(1.0)
# The checks of the current password per user in 15 minutes (service.users.check_current_password): for a new email
# address and the old password of a password change on the profile (web.forms), and when an admin demotes their own
# account (service.views), so that they cannot be used to guess the password
PASSWORD_CHECKS_PER_USER = RateLimit(5, 15 * 60)
# The checks of the password of a user for the welcome email per user in 15 minutes (service.views.user_welcome): an
# admin enters the password to include, so without the limit an admin could guess the password a user chose
WELCOME_PASSWORD_CHECKS = RateLimit(5, 15 * 60)
# The attempts to enter the password of a server (stored or set in the environment) on the settings page to use another
# host, per password in 15 minutes (service.validation), so that it cannot be guessed
SERVER_PASSWORD_ATTEMPTS = RateLimit(10, 15 * 60)
# The connection tests and test emails an admin may start per minute on the settings page (service.views): a test
# connects to any host and port the admin enters and tells whether it answers, so the limit keeps it from scanning
# the network of the server
CONNECTION_TESTS_PER_USER = RateLimit(10, 60)

LIMITS = (
    MAILS_PER_ADDRESS,
    CONFIRMATIONS_PER_USER,
    EMAIL_CHANGES_PER_USER,
    PASSWORD_RESETS_PER_IP,
    LOGIN_ATTEMPTS,
    PASSWORD_CHECKS_PER_USER,
    WELCOME_PASSWORD_CHECKS,
    SERVER_PASSWORD_ATTEMPTS,
    CONNECTION_TESTS_PER_USER,
)


def reset_all() -> None:
    """Forget the hits of all limits, e.g. between tests."""
    for limit in LIMITS:
        limit.reset()
