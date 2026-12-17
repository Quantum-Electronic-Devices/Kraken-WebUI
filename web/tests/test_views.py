"""Tests of the page shells and the login view."""

from unittest import mock
from uuid import uuid4

import pymongo.errors
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User  # pylint: disable=imported-auth-user  # For the type hints
from django.test import TestCase, override_settings
from django.urls import reverse

from service import effective
from service.models import ServiceSettings
from service.tests.helpers import DEFAULT_WEB, isolate_settings
from web import views


class PageTests(TestCase):
    """The pages render for logged-in users only and carry the API URLs."""

    # Created in setUpTestData()
    user: User
    staff: User

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("alice", password="pw-123456!")
        cls.staff = get_user_model().objects.create_user("bob", password="pw-123456!", is_staff=True)

    def test_pages_require_login(self):
        """Anonymous users are redirected to the login page."""
        for url in (
            reverse("web:topology"),
            reverse("web:live"),
            reverse("web:config"),
            reverse("web:config-list", args=["hosts"]),
            reverse("web:config-new", args=["hosts"]),
            reverse("web:config-edit", args=["hosts", uuid4()]),
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertTrue(response["Location"].startswith(reverse("login")), url)

    def test_pages_span_the_whole_screen(self):
        """The pages of the navigation use the full width of the window."""
        superuser = get_user_model().objects.create_superuser("root", password="pw-123456!")
        self.client.force_login(superuser)
        for url in (
            reverse("web:topology"),
            reverse("web:live"),
            reverse("web:config-list", args=["hosts"]),
            reverse("web:config-new", args=["hosts"]),
            reverse("web:config-edit", args=["hosts", uuid4()]),
            reverse("web:admin-settings"),
            reverse("web:admin-users"),
        ):
            self.assertContains(self.client.get(url), '<main class="page page--wide">', msg_prefix=url)

    def test_topology(self):
        """The topology page links the graph API and marks the navigation."""
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:topology"))
        self.assertContains(response, 'data-graph-url="/api/topology/graph/"')
        # The "Live" line of the configuration, rendered with the page, instead of a lead
        self.assertContains(response, '<p id="live-line" class="live-line status-dot ')
        self.assertNotContains(response, "page-head__lead")
        self.assertNotContains(response, "data-stream-url")
        self.assertContains(response, 'data-node-logs-url="/api/live/nodes/00000000-0000-0000-0000-000000000000/logs/"')
        self.assertContains(response, 'aria-current="page">Topology')
        self.assertContains(response, "js/pages/topology.js")
        self.assertContains(response, "js/pages/header.js")
        # The modules of the header and of the page are preloaded once each
        self.assertContains(response, '<link rel="modulepreload" href="/static/js/lib/api.js">', count=1)
        self.assertContains(response, '<link rel="modulepreload" href="/static/js/topology/render.js">', count=1)
        self.assertContains(response, 'src="/static/logo_small_dark.svg" alt="QED"')
        self.assertContains(response, 'breadcrumbs__item--current" aria-current="page">Topology</span>')
        self.assertContains(response, "<title>Topology | Kraken</title>")
        self.assertNotContains(response, "· editor")

    def test_header_mqtt_state(self):
        """The header is rendered with the state of the MQTT listener, so that it does not change on every page."""
        self.client.force_login(self.user)
        stopped = {"state": "stopped", "connected": False}
        with mock.patch("realtime.context_processors.get_listener_status", return_value=stopped):
            response = self.client.get(reverse("web:topology"))
        self.assertContains(response, '<span class="status-dot status-dot--error" data-status="mqtt"')
        self.assertContains(response, 'title="MQTT stopped" aria-label="MQTT stopped">MQTT</span>')
        connected = {"state": "connected", "connected": True}
        with mock.patch("realtime.context_processors.get_listener_status", return_value=connected):
            response = self.client.get(reverse("web:live"))
        self.assertContains(response, '<span class="status-dot status-dot--ok" data-status="mqtt"')
        self.assertContains(response, 'title="MQTT connected" aria-label="MQTT connected">MQTT</span>')

    def test_header_data_db_state(self):
        """The header is rendered with the state of the sensor data database: grey without a host."""
        self.client.force_login(self.user)
        for state, reason, css, text, title in (
            ("connected", None, "status-dot status-dot--ok", "PostgreSQL connected", ""),
            ("disconnected", "refused", "status-dot status-dot--error", "PostgreSQL disconnected", "&#10;refused"),
            ("read-only", "standby", "status-dot status-dot--warning", "PostgreSQL read-only", "&#10;standby"),
            ("unconfigured", None, "status-dot ", "PostgreSQL not configured", ""),
        ):
            with self.subTest(state=state):
                status = {"state": state, "reason": reason}
                with mock.patch("service.datapool.get_status", return_value=status):
                    response = self.client.get(reverse("web:topology"))
                self.assertContains(
                    response,
                    f'<span class="{css}" data-status="datadb" title="{text}{title}" aria-label="{text}">'
                    "PostgreSQL</span>",
                )

    def test_header_config_db_state(self):
        """The header is rendered with the state of the configuration database."""
        self.client.force_login(self.user)
        for state, reason, css, title in (
            ("connected", None, "status-dot status-dot--ok", "MongoDB connected"),
            ("disconnected", "refused", "status-dot status-dot--error", "MongoDB disconnected&#10;refused"),
            ("read-only", "secondary", "status-dot status-dot--warning", "MongoDB read-only&#10;secondary"),
        ):
            with self.subTest(state=state):
                status = {"state": state, "reason": reason}
                with mock.patch("configdb.status.get_status", return_value=status):
                    response = self.client.get(reverse("web:topology"))
                self.assertContains(
                    response,
                    f'<span class="{css}" data-status="configdb" title="{title}" aria-label="MongoDB {state}">'
                    "MongoDB</span>",
                )
        # A client that cannot be created is shown as its state
        with mock.patch("realtime.context_processors.get_repository", side_effect=pymongo.errors.InvalidURI("Bad")):
            response = self.client.get(reverse("web:topology"))
        self.assertContains(response, 'data-status="configdb" title="MongoDB ')

    def test_live(self):
        """The live page passes preselected topics as JSON."""
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:live"), {"topic": ["a/b", "c"]})
        self.assertNotContains(response, "data-stream-url")
        self.assertContains(response, '<script id="live-selected-topics" type="application/json">["a/b", "c"]</script>')
        self.assertContains(response, "uPlot.min.css")
        self.assertContains(response, 'breadcrumbs__item--current" aria-current="page">Live data</span>')

    def test_config_redirects_to_first_collection(self):
        """/config/ opens the first collection."""
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:config"))
        self.assertRedirects(response, reverse("web:config-list", args=["hosts"]))

    def test_config_list(self):
        """The list shows the collection tabs and the search box; only staff can create documents."""
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:config-list", args=["tinkerforge-sensors"]))
        self.assertContains(response, 'data-collection="tinkerforge-sensors"')
        self.assertNotContains(response, "data-stream-url")
        self.assertContains(response, 'data-can-edit="false"')
        # The "Live" line is rendered with the page, so it does not push the page down once loaded
        self.assertContains(response, '<p id="live-line" class="live-line status-dot ')
        self.assertNotContains(response, reverse("web:config-new", args=["tinkerforge-sensors"]))
        # The search box of the tab bar, for everyone
        self.assertContains(response, 'id="config-search"')
        self.client.force_login(self.staff)
        response = self.client.get(reverse("web:config-list", args=["tinkerforge-sensors"]))
        self.assertContains(response, 'data-can-edit="true"')
        self.assertContains(response, reverse("web:config-new", args=["tinkerforge-sensors"]))
        self.assertContains(response, "New Tinkerforge sensor</a>")  # a brand name keeps its capital
        self.assertContains(response, "· editor")

    def test_config_edit_data_db(self):
        """The editor knows whether a sensor data database is configured."""
        self.client.force_login(self.staff)
        url = reverse("web:config-edit", args=["generic-sensors", uuid4()])
        with mock.patch.object(effective, "data_database_settings", return_value={"host": None}):
            self.assertContains(self.client.get(url), 'data-data-db="false"')
        with mock.patch.object(effective, "data_database_settings", return_value={"host": "postgres://db/sensors"}):
            self.assertContains(self.client.get(url), 'data-data-db="true"')

    def test_config_edit_settings_url(self):
        """Only admins get the link to the settings page."""
        url = reverse("web:config-edit", args=["generic-sensors", uuid4()])
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(url), 'data-settings-url=""')
        admin = get_user_model().objects.create_superuser("carol", password="pw-123456!")
        self.client.force_login(admin)
        self.assertContains(self.client.get(url), f'data-settings-url="{reverse("web:admin-settings")}"')

    def test_config_edit(self):
        """The editor gets the document id (empty for new documents) and breadcrumbs."""
        self.client.force_login(self.staff)
        doc_id = uuid4()
        response = self.client.get(reverse("web:config-edit", args=["hosts", doc_id]))
        self.assertContains(response, f'data-doc-id="{doc_id}"')
        self.assertNotContains(response, "data-stream-url")
        self.assertContains(response, 'class="breadcrumbs__item breadcrumbs__item--current" aria-current="page">Edit')
        self.assertContains(response, "<title>Edit | Sensor hosts | Configuration | Kraken</title>")
        response = self.client.get(reverse("web:config-new", args=["hosts"]))
        self.assertContains(response, 'data-doc-id=""')
        self.assertContains(response, 'aria-current="page">New')

    def test_unknown_collection(self):
        """Unknown collections are a 404."""
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("web:config-list", args=["nope"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("web:config-new", args=["nope"])).status_code, 404)


@override_settings(KRAKEN_WEB=DEFAULT_WEB)
class LoginTests(TestCase):
    """The login page and the "keep me signed in" option."""

    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user("alice", email="alice@example.com", password="pw-123456!")

    def setUp(self):
        isolate_settings(self)
        for limit in (views.LOGIN_ATTEMPTS_PER_IP, views.LOGIN_ATTEMPTS_PER_USER):
            limit.reset()
            self.addCleanup(limit.reset)
        # The clock of the throttle: every call is 10 s later, unless a test sets `step`
        self.now, self.step = 0.0, 10.0

        def clock():
            self.now += self.step
            return self.now

        for limit in (views.LOGIN_ATTEMPTS_PER_IP, views.LOGIN_ATTEMPTS_PER_USER):
            patcher = mock.patch.object(limit, "_clock", clock)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_attempts_are_throttled(self):
        """One sign-in attempt per second per client address and per username; a throttled one checks no password."""
        url = reverse("login")
        self.step = 0.0
        self.client.post(url, {"username": "alice", "password": "wrong"})
        # The same client half a second later: refused, even with the right password
        self.now += 0.5
        with (
            self.assertLogs("web.views", "WARNING") as logs,
            mock.patch("django.contrib.auth.forms.authenticate") as authenticate,
        ):
            response = self.client.post(url, {"username": " Alice ", "password": "pw-123456!"})
        authenticate.assert_not_called()
        self.assertContains(response, "Too many sign-in attempts. Wait a second and try again.", status_code=429)
        self.assertContains(response, 'value=" Alice "', status_code=429)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(logs.output, ["WARNING:web.views:web: sign-in attempt for 'alice' from 127.0.0.1 throttled"])
        # Another client, the same username: refused as well
        with self.assertLogs("web.views", "WARNING"):
            response = self.client.post(url, {"username": "ALICE", "password": "x"}, REMOTE_ADDR="192.0.2.7")
        self.assertEqual(response.status_code, 429)
        # Another username from another client is checked
        response = self.client.post(url, {"username": "bob", "password": "x"}, REMOTE_ADDR="192.0.2.8")
        self.assertContains(response, "Please enter a correct username")
        # More than a second later the attempt is checked again
        self.now += 1.0
        response = self.client.post(url, {"username": "alice", "password": "pw-123456!"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_throttled_without_address(self):
        """A request without a client address is throttled under the empty address."""
        self.step = 0.0
        self.client.post(reverse("login"), {"username": "bob", "password": "x"}, REMOTE_ADDR="")
        with self.assertLogs("web.views", "WARNING") as logs:
            response = self.client.post(reverse("login"), {"username": "carol", "password": "x"}, REMOTE_ADDR="")
        self.assertEqual(response.status_code, 429)
        self.assertIn("from an unknown address throttled", logs.output[0])

    def remember_me(self):
        """Log in with "keep me signed in" and return the session age in seconds."""
        self.client.post(reverse("login"), {"username": "alice", "password": "pw-123456!", "remember_me": "1"})
        self.assertFalse(self.client.session.get_expire_at_browser_close())
        return self.client.session.get_expiry_age()

    def test_login_page(self):
        """The login page renders without the site header."""
        response = self.client.get(reverse("login"))
        self.assertContains(response, "Keep me signed in")
        self.assertContains(response, "<title>Sign in | Kraken</title>")
        self.assertNotContains(response, "site-header")
        # The font is fetched along with kraken.css, it does not wait for the stylesheet
        self.assertContains(
            response,
            '<link rel="preload" href="/static/fonts/Rubik/Rubik-VariableFont_wght.woff2" as="font" type="font/woff2"'
            " crossorigin>",
        )
        self.assertContains(response, 'class="login__logo" src="/static/logo_small_dark.svg" alt="QED"')
        self.assertNotContains(response, "alert--error")
        # One field for the username or the email address, still named "username" for password managers
        self.assertContains(response, "Username or email")
        self.assertContains(response, 'name="username" autocomplete="username"')

    def test_wrong_password(self):
        """Wrong credentials show the error banner."""
        response = self.client.post(reverse("login"), {"username": "alice", "password": "wrong"})
        self.assertContains(response, "alert--error")

    def test_email(self):
        """Users can sign in with their email address, ignoring the case; the input is kept on errors."""
        response = self.client.post(reverse("login"), {"username": "Alice@Example.com", "password": "wrong"})
        self.assertContains(response, "alert--error")
        self.assertContains(response, 'value="Alice@Example.com"')
        response = self.client.post(reverse("login"), {"username": "Alice@Example.com", "password": "pw-123456!"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(self.client.session["_auth_user_id"], str(get_user_model().objects.get(username="alice").pk))
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_email_remember_me(self):
        """The "keep me signed in" option works the same with the email address."""
        self.client.post(
            reverse("login"), {"username": "alice@example.com", "password": "pw-123456!", "remember_me": "1"}
        )
        self.assertEqual(self.client.session.get_expiry_age(), 14 * 86400)

    def test_inactive_user(self):
        """Inactive users cannot sign in with the username or the email address."""
        get_user_model().objects.filter(username="alice").update(is_active=False)
        for username in ("alice", "alice@example.com"):
            response = self.client.post(reverse("login"), {"username": username, "password": "pw-123456!"})
            self.assertEqual(response.status_code, 200, username)
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_session_ends_with_browser(self):
        """Without "keep me signed in" the session expires when the browser closes."""
        response = self.client.post(reverse("login"), {"username": "alice", "password": "pw-123456!"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_remember_me(self):
        """With "keep me signed in" the session lasts the default 14 days."""
        self.assertEqual(self.remember_me(), 14 * 86400)

    def test_session_days_of_settings_page(self):
        """The session length of the settings page applies to the next login."""
        ServiceSettings.objects.create(session_days=3)
        self.assertEqual(self.remember_me(), 3 * 86400)

    def test_session_days_of_environment(self):
        """DJANGO_SESSION_DAYS wins over the settings page."""
        ServiceSettings.objects.create(session_days=3)
        with mock.patch.dict("os.environ", {"DJANGO_SESSION_DAYS": "30"}):
            self.assertEqual(self.remember_me(), 30 * 86400)

    def test_logout(self):
        """Signing out returns to the login page."""
        self.client.post(reverse("login"), {"username": "alice", "password": "pw-123456!"})
        response = self.client.post(reverse("logout"))
        self.assertRedirects(response, reverse("login"))
