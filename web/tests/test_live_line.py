"""Tests of the "Live" line under the title of the configuration lists, the service settings and the profile."""

from datetime import UTC, datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from configdb.changes import change_event, get_change_hub, reset_change_hub, status_event
from service.models import AccountsChange, ServiceSettings
from service.tests.helpers import isolate_settings
from web.live_line import (
    CONFIG_HINT,
    PROFILE_HINT,
    SETTINGS_HINT,
    UNAVAILABLE,
    USERS_HINT,
    config_live_line,
    last_change,
    live_line,
    profile_live_line,
    settings_live_line,
    users_live_line,
)

AT = "2026-12-07T13:02:00.000Z"


class LiveLineTests(SimpleTestCase):
    """The text, the dot and the tooltip. The last change is passed on for the page, which adds it to the text."""

    def test_last_change(self):
        """An unknown user is only "outside the web UI" where that is what it means."""
        self.assertIsNone(last_change(None, "alice"))
        self.assertEqual(last_change(AT, "alice", outside=True), {"at": AT, "user": "alice", "outside": False})
        self.assertEqual(last_change(AT, None, outside=True), {"at": AT, "user": None, "outside": True})
        self.assertEqual(last_change(AT, None), {"at": AT, "user": None, "outside": False})

    def test_profile(self):
        """The profile page is live, without a last change."""
        self.assertEqual(profile_live_line(), {"ok": True, "text": "Live", "title": PROFILE_HINT, "last": None})

    def test_text(self):
        """Live, or unavailable with the reason as the tooltip. The text does not name the last change."""
        self.assertEqual(
            live_line(True, None, None, "hint"), {"ok": True, "text": "Live", "title": "hint", "last": None}
        )
        last = last_change(AT, "alice")
        self.assertEqual(
            live_line(True, None, last, "hint"), {"ok": True, "text": "Live", "title": "hint", "last": last}
        )
        self.assertEqual(
            live_line(False, "down", last, "hint"), {"ok": False, "text": UNAVAILABLE, "title": "down", "last": last}
        )
        self.assertEqual(live_line(False, None, None, "hint")["title"], "")


class ConfigLiveLineTests(SimpleTestCase):
    """The configuration lists: the change stream, or before it has started, the configuration database."""

    def setUp(self):
        reset_change_hub()
        self.addCleanup(reset_change_hub)

    def test_before_the_stream(self):
        """Without a status of the stream, the line follows the configuration database."""
        for state in ("connected", "connecting"):
            with mock.patch("configdb.status.get_status", return_value={"state": state, "reason": None}):
                self.assertEqual(config_live_line(), {"ok": True, "text": "Live", "title": CONFIG_HINT, "last": None})
        # Not the error of the driver, which names the servers
        down = {"state": "disconnected", "reason": "db.example.com:27017: refused"}
        with mock.patch("configdb.status.get_status", return_value=down):
            line = config_live_line()
        self.assertFalse(line["ok"])
        self.assertTrue(line["title"])
        self.assertNotIn("db.example.com", line["title"])

    def test_stream(self):
        """The status and the last change of the stream."""
        hub = get_change_hub()
        hub.publish(status_event(True))
        time = datetime(2026, 12, 7, 13, 2, tzinfo=UTC)
        hub.publish(change_event("update", "hosts", "a", {"id": "a", "_revision": "r1"}, None, time=time))
        line = config_live_line()
        self.assertEqual(line["text"], "Live")
        self.assertEqual(line["last"], {"at": AT, "user": None, "outside": True})
        hub.publish(status_event(False, "MongoDB is not a replica set"))
        self.assertEqual(config_live_line()["title"], "MongoDB is not a replica set")


class SettingsLiveLineTests(TestCase):
    """The service settings: always live, with their last change."""

    def setUp(self):
        isolate_settings(self)

    def test_users(self):
        """The user accounts are live: without a last change, then changed by an admin."""
        self.assertEqual(users_live_line(), {"ok": True, "text": "Live", "title": USERS_HINT, "last": None})
        carol = get_user_model().objects.create_user("carol")
        AccountsChange(updated_at=datetime(2026, 12, 7, 13, 2, tzinfo=UTC), updated_by=carol).save()
        self.assertEqual(
            users_live_line()["last"], {"at": "2026-12-07T13:02:00+00:00", "user": "carol", "outside": False}
        )

    def test_settings(self):
        """Not changed yet, then changed by an admin."""
        self.assertEqual(settings_live_line(), {"ok": True, "text": "Live", "title": SETTINGS_HINT, "last": None})
        instance = ServiceSettings.load()
        instance.updated_at = datetime(2026, 12, 7, 13, 2, tzinfo=UTC)
        instance.updated_by = get_user_model().objects.create_user("carol")
        instance.save()
        self.assertEqual(
            settings_live_line()["last"], {"at": "2026-12-07T13:02:00+00:00", "user": "carol", "outside": False}
        )
