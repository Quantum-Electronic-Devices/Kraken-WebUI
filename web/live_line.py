"""
The "Live" line under the title of the configuration lists and the service settings: whether the page follows the
changes, and when and by whom the last change was made, e.g. "Live · last change 2026-12-07 14:02 by alice".

The pages are rendered with it, so that it does not appear after the page has loaded and push the page down. The
pages keep it up to date from then on, with the same text (static/js/lib/live_line.js).
"""

from datetime import datetime
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from configdb import status as config_status
from configdb.changes import stream_state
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


def _local_time(value: str) -> str:
    """Format an ISO 8601 time as "YYYY-MM-DD HH:MM" in the time zone of the server."""
    parsed: datetime | None = parse_datetime(value)
    if parsed is None:
        return value
    return timezone.localtime(parsed).strftime("%Y-%m-%d %H:%M")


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
        The last change, see :func:`last_change`.
    hint: str
        The tooltip while the page is live.

    Returns
    -------
    dict
        ``{"ok": bool, "text": str, "title": str, "last": dict or None}``.
    """
    if not live:
        return {"ok": False, "text": UNAVAILABLE, "title": reason or "", "last": last}
    text = "Live"
    if last is not None:
        text += f" · last change {_local_time(last['at'])}"
        if last["user"]:
            text += f" by {last['user']}"
        elif last["outside"]:
            text += " outside the web UI"
    return {"ok": True, "text": text, "title": hint, "last": last}


def config_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the configuration lists: the status of the change stream and its last change. Before the
    stream has started, the line follows the configuration database; while its client is still connecting (e.g. right
    after the start), it is live, as the stream reports a failure a moment later anyway.

    Returns
    -------
    dict
        See :func:`live_line`.
    """
    status, change = stream_state()
    if status is None:
        database = config_status.get_status()
        status = {"live": database["state"] != config_status.DISCONNECTED, "reason": database["reason"]}
    last = last_change(change["at"], change["user"], outside=True) if change is not None else None
    return live_line(bool(status["live"]), status.get("reason"), last, CONFIG_HINT)


def settings_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the service settings with their last change.

    Returns
    -------
    dict
        See :func:`live_line`.
    """
    change = effective.last_change()
    return live_line(True, None, last_change(change["updated_at"], change["updated_by"]), SETTINGS_HINT)


def profile_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the profile page, which merges the changes saved elsewhere into its form.

    Returns
    -------
    dict
        See :func:`live_line`.
    """
    return live_line(True, None, None, PROFILE_HINT)


def users_live_line() -> dict[str, Any]:
    """
    Return the "Live" line of the user accounts, which follow the changes saved elsewhere, with their last change.

    Returns
    -------
    dict
        See :func:`live_line`.
    """
    change = users_last_change()
    return live_line(True, None, last_change(change["updated_at"], change["updated_by"]), USERS_HINT)
