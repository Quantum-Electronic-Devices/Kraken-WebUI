"""
A simple rate limit in memory, and all the limits of the web interface, so that they can be seen and changed in one
place.

The limits are kept per process and starts over when the web interface is restarted, which is good enough for the single
process of the web interface: it only keeps somebody from flooding a mailbox or the SMTP server.
"""

import threading
import time
from collections import deque
from collections.abc import Callable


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
# The sign-in attempts per second, per client address and per username (web.views.LoginView), so that passwords cannot
# be guessed fast
LOGIN_ATTEMPTS_PER_IP = RateLimit(1, 1.0)
LOGIN_ATTEMPTS_PER_USER = RateLimit(1, 1.0)

LIMITS = (
    MAILS_PER_ADDRESS,
    CONFIRMATIONS_PER_USER,
    EMAIL_CHANGES_PER_USER,
    PASSWORD_RESETS_PER_IP,
    LOGIN_ATTEMPTS_PER_IP,
    LOGIN_ATTEMPTS_PER_USER,
)


def reset_all() -> None:
    """Forget the hits of all limits, e.g. between tests."""
    for limit in LIMITS:
        limit.reset()
