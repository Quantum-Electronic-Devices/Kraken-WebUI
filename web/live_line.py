"""
The "Live" line under the title of the configuration lists and the service settings: whether the page follows the
changes, and when and by whom the last change was made, e.g. "Live · last change 2026-12-07 14:02 by alice".

The pages are rendered with it, so that it does not appear after the page has loaded and push the page down. The last
change is rendered as data only: the page adds it to the text and keeps the line up to date from then on
(static/js/lib/live_line.js), as its time is shown in the time zone of the browser, which the server does not know.
"""

from typing import Any

from configdb import status as config_status
from configdb.changes import stream_state
from configdb.watcher import UNREACHABLE_REASON
from service import effective
from service.users import last_change as users_last_change

UNAVAILABLE = "Live updates unavailable"
CONFIG_HINT = "Changes are written to MongoDB. The running Kraken nodes pick them up immediately."
SETTINGS_HINT = "Changes saved by other admins are shown here as soon as they are saved."
USERS_HINT = "Changes saved elsewhere, e.g. by another admin or on the profile page, are shown here at once."
PROFILE_HINT = "Changes saved elsewhere, e.g. by an admin, are merged into the form as soon as they are saved."


def last_change(at: str | None, user: str | None, *, outside: bool = False) -> dict[str, Any] | None:
    """
    Describe the last change.

    Parameters
    ----------
    at: str or None
        The time of the change in ISO 8601 format. None if there was none.
    user: str or None
        The user who made the change, None if unknown.
    outside: bool, default=False
        True if an unknown user means the change was made outside the web interface, e.g. with mongosh.

    Returns
    -------
    dict or None
        ``{"at": str, "user": str or None, "outside": bool}``, None without a time.
    """
    if at is None:
        return None
    return {"at": at, "user": user, "outside": outside and user is None}


def live_line(live: bool, reason: str | None, last: dict[str, Any] | None, hint: str) -> dict[str, Any]:
    """
    Return the context of ``components/live_line.html``.

    Parameters
    ----------
    live: bool
        True if the page follows the changes.
    reason: str or None
        Why it does not, the tooltip.
    last: dict or None
        The last change, see :func:`last_change`. The page adds it to the text.
    hint: str
        The tooltip while the page is live.

    Returns
    -------
    dict
        ``{"ok": bool, "text": str, "title": str, "last": dict or None}``.
    """
    if not live:
        return {"ok": False, "text": UNAVAILABLE, "title": reason or "", "last": last}
    return {"ok": True, "text": "Live", "title": hint, "last": last}


def config_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the configuration lists: the status of the change stream and its last change. Before the
    stream has started, the line follows the configuration database; while its client is still connecting (e.g. right
    after the start), it is live, as the stream reports a failure a moment later anyway. The reason of a disconnected
    database is the one the stream reports, not the error of the driver: that names the servers, which only admins get
    (see :data:`realtime.snapshots.ADMIN_ONLY`).
    """
    status, change = stream_state()
    if status is None:
        live = config_status.get_status()["state"] != config_status.DISCONNECTED
        status = {"live": live, "reason": None if live else UNREACHABLE_REASON}
    last = last_change(change["at"], change["user"], outside=True) if change is not None else None
    return live_line(bool(status["live"]), status.get("reason"), last, CONFIG_HINT)


def settings_live_line() -> dict[str, Any]:
    """Return the "Live" line of the service settings with their last change, see :func:`live_line`."""
    change = effective.last_change()
    return live_line(True, None, last_change(change["updated_at"], change["updated_by"]), SETTINGS_HINT)


def profile_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the profile page, which merges the changes saved elsewhere into its form, see
    :func:`live_line`.
    """
    return live_line(True, None, None, PROFILE_HINT)


def users_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the user accounts, which follow the changes saved elsewhere, with their last change, see
    :func:`live_line`.
    """
    change = users_last_change()
    return live_line(True, None, last_change(change["updated_at"], change["updated_by"]), USERS_HINT)
