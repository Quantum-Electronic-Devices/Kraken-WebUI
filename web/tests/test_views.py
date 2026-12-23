"""Tests of the page shells and the login view."""

import asyncio
from unittest import mock
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from configdb.repository import reset_repository
from core import ratelimit
from core.dbstate import UNAVAILABLE_MESSAGE
from realtime.snapshots import MQTT_UNAVAILABLE
from service import effective
from service.models import ServiceSettings, User
from service.tests.helpers import DEFAULT_CONFIG_DATABASE, DEFAULT_WEB, isolate_settings
from web import views


class PageTests(TestCase):
    """The pages render for logged-in users only and carry the API URLs."""

    # Created in setUpTestData()
    user: User
    staff: User
    admin: User

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("alice", password="pw-123456!")
        cls.staff = get_user_model().objects.create_user("bob", password="pw-123456!", is_staff=True)
        cls.admin = get_user_model().objects.create_superuser("erin", password="pw-123456!")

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
        self.client.force_login(self.admin)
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
        self.client.force_login(self.admin)
        for state, reason, css, text, title in (
            ("connected", None, "status-dot status-dot--ok", "PostgreSQL connected", ""),
            ("disconnected", "refused", "status-dot status-dot--error", "PostgreSQL disconnected", "&#10;refused"),
            ("read-only", "standby", "status-dot status-dot--warning", "PostgreSQL read-only", "&#10;standby"),
            ("unconfigured", None, "status-dot ", "PostgreSQL not configured", ""),
        ):
            with self.subTest(state=state):
                status = {"state": state, "reason": reason, "limited": False}
                with mock.patch("service.datapool.get_status", return_value=status):
                    response = self.client.get(reverse("web:topology"))
                self.assertContains(
                    response,
                    f'<span class="{css}" data-status="datadb" title="{text}{title}" aria-label="{text}">'
                    "PostgreSQL</span>",
                )

    def test_header_data_db_limited(self):
        """A limited sensor data database is a warning; only an admin is told what does not work."""
        status = {"state": "connected", "reason": "No SELECT.", "limited": True}
        dot = '<span class="status-dot status-dot--warning" data-status="datadb" title="PostgreSQL connected (limited)'
        label = 'aria-label="PostgreSQL connected (limited)">PostgreSQL</span>'
        for admin, title in ((False, ""), (True, "&#10;No SELECT.")):
            with self.subTest(admin=admin):
                self.user.is_superuser = admin
                self.user.save()
                self.client.force_login(self.user)
                with mock.patch("service.datapool.get_status", return_value=status):
                    response = self.client.get(reverse("web:topology"))
                self.assertContains(response, f'{dot}{title}" {label}')

    def test_header_reasons_for_admins_only(self):
        """Only admins get the errors of the services in the tooltips, which name servers, the others one plain text."""
        mqtt = {"state": "disconnected", "connected": False}
        mongo = {"state": "disconnected", "reason": "db.example.com:27017 is down"}
        postgres = {"state": "read-only", "reason": "pg.example.com:5432 is a standby", "limited": False}
        for user in (self.user, self.staff):
            self.client.force_login(user)
            with (
                mock.patch("realtime.context_processors.get_listener_status", return_value=mqtt),
                mock.patch("configdb.status.get_status", return_value=mongo),
                mock.patch("service.datapool.get_status", return_value=postgres),
            ):
                response = self.client.get(reverse("web:topology"))
            self.assertContains(response, f'title="{MQTT_UNAVAILABLE}" aria-label=')
            self.assertContains(response, f'title="{UNAVAILABLE_MESSAGE}" aria-label=')
            self.assertContains(response, 'title="PostgreSQL read-only" aria-label="PostgreSQL read-only">')
            self.assertNotContains(response, "is down")
            self.assertNotContains(response, "standby")

    def test_header_config_db_state(self):
        """The header is rendered with the state of the configuration database."""
        self.client.force_login(self.admin)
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
        # A client that cannot be created is shown as its state, also if the driver refuses the host with a ValueError
        self.addCleanup(reset_repository)
        for host in ("nope://db.example.com", "mongodb://db.example.com:99999"):
            reset_repository()
            with (
                self.subTest(host=host),
                override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE | {"host": host}),
            ):
                with self.assertLogs("configdb.status", "WARNING"):
                    response = self.client.get(reverse("web:topology"))
            self.assertContains(response, 'data-status="configdb" title="MongoDB disconnected&#10;')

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
        admin = get_user_model().objects.create_superuser("frank", password="pw-123456!")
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

    def test_viewers_cannot_open_new_config(self):
        """A viewer who opens the form of a new document, e.g. from a shared link, is sent to the list."""
        self.client.force_login(self.user)
        response = self.client.get(reverse("web:config-new", args=["hosts"]) + "?id=x")
        self.assertRedirects(response, reverse("web:config-list", args=["hosts"]), fetch_redirect_response=False)
        # A stored document stays readable
        self.assertEqual(self.client.get(reverse("web:config-edit", args=["hosts", uuid4()])).status_code, 200)


@override_settings(KRAKEN_WEB=DEFAULT_WEB)
class LoginTests(TestCase):
    """The login page and the "keep me signed in" option."""

    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user("alice", email="alice@example.com", password="pw-123456!")

    def setUp(self):
        isolate_settings(self)
        # The key of alice in the sign-in limit
        self.alice_key = f"user:{get_user_model().objects.get(username='alice').pk}"
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        # The clock of the sign-in gate: every reading is 10 s later, unless a test sets `step`
        self.now, self.step = 0.0, 10.0
        self.slept: list[float] = []
        # How long a fake wait lets the other requests run, in real seconds
        self.real_wait = 0.0

        def clock():
            self.now += self.step
            return self.now

        async def sleep(seconds):
            until = self.now + seconds
            self.slept.append(seconds)
            await asyncio.sleep(self.real_wait)  # Let the other attempts run meanwhile
            self.now = max(self.now, until)

        for name, fake in (("_clock", clock), ("_sleep", sleep)):
            patcher = mock.patch.object(ratelimit.LOGIN_ATTEMPTS, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_quick_attempt_waits(self):
        """An attempt right after another of the same client waits for the second to end, and is then checked."""
        url = reverse("login")
        self.step = 0.0
        self.client.post(url, {"username": "alice", "password": "wrong"})
        self.now += 0.25
        with self.assertLogs("web.views", "WARNING") as logs:
            response = self.client.post(url, {"username": "alice", "password": "pw-123456!"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)  # Checked, and signed in
        self.assertEqual(self.slept, [0.75])
        self.assertEqual(
            logs.output,
            [f"WARNING:web.views:web: sign-in attempt for 'alice' ({self.alice_key}) from 127.0.0.1 delayed by 0.8 s"],
        )
        # Showing the login page is no sign-in attempt: it does not wait
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.slept, [0.75])

    def test_other_client_and_user_do_not_wait(self):
        """Another username from another client is checked at once; the same username from elsewhere waits."""
        url = reverse("login")
        self.step = 0.0
        self.client.post(url, {"username": "alice", "password": "wrong"})
        with self.assertNoLogs("web.views", "WARNING"):
            response = self.client.post(url, {"username": "bob", "password": "x"}, REMOTE_ADDR="192.0.2.8")
        self.assertContains(response, "Please enter a correct username")
        with self.assertLogs("web.views", "WARNING") as logs:
            self.client.post(url, {"username": " alice ", "password": "x"}, REMOTE_ADDR="")
        self.assertIn(f"for 'alice' ({self.alice_key}) from an unknown address delayed by 1.0 s", logs.output[0])
        self.assertNotContains(self.client.get(url), "Too many")

    def test_one_limit_per_account(self):
        """The username, the email address and other spellings of them (NFKC, case of the email) share one limit."""
        url = reverse("login")
        self.step = 0.0
        self.client.post(url, {"username": "alice", "password": "wrong"})
        for number, login in enumerate(("Alice@Example.COM", "\uff41\uff4c\uff49\uff43\uff45", "alice@example.com")):
            with self.subTest(login), self.assertLogs("web.views", "WARNING") as logs:
                response = self.client.post(
                    url, {"username": login, "password": "wrong"}, REMOTE_ADDR=f"192.0.2.{number + 1}"
                )
            self.assertContains(response, "Please enter a correct username")
            self.assertIn(f"({self.alice_key}) from 192.0.2.{number + 1} delayed by 1.0 s", logs.output[0])
        self.assertEqual(self.slept, [1.0, 1.0, 1.0])
        # The full-width spelling signs in alice like the form reads it
        self.now += 1.0
        response = self.client.post(url, {"username": "\uff41\uff4c\uff49\uff43\uff45", "password": "pw-123456!"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_unknown_names_are_limited_too(self):
        """A name of no account is limited per name like an account, ignoring the case and other spellings."""
        url = reverse("login")
        self.step = 0.0
        self.client.post(url, {"username": "nobody", "password": "wrong"})
        for number, login in enumerate(("NOBODY", "\uff4e\uff4f\uff42\uff4f\uff44\uff59")):
            with self.subTest(login), self.assertLogs("web.views", "WARNING") as logs:
                self.client.post(url, {"username": login, "password": "wrong"}, REMOTE_ADDR=f"192.0.2.{number + 1}")
            self.assertIn(f"(name:nobody) from 192.0.2.{number + 1} delayed by 1.0 s", logs.output[0])
        # Another unknown name, and an unknown email address, have their own limits
        with self.assertNoLogs("web.views", "WARNING"):
            self.client.post(url, {"username": "nobody2", "password": "wrong"}, REMOTE_ADDR="192.0.2.8")
            self.client.post(url, {"username": "nobody@example.com", "password": "x"}, REMOTE_ADDR="192.0.2.9")
        self.assertEqual(self.slept, [1.0, 1.0])

    def test_login_limit_key(self):
        """The keys of the sign-in limit: of the account, else of the name."""
        alice = get_user_model().objects.get(username="alice")
        Alice = get_user_model().objects.create_user("Alice", password="pw-123456!")  # pylint: disable=invalid-name
        self.assertEqual(views.login_limit_key("alice"), f"user:{alice.pk}")
        self.assertEqual(views.login_limit_key("Alice"), f"user:{Alice.pk}")  # Usernames are case-sensitive
        self.assertEqual(views.login_limit_key("ALICE"), "name:alice")
        self.assertEqual(views.login_limit_key(""), "name:")
        long = "\uff41" * 200  # Too long for the form, which checks no password: not normalized
        self.assertEqual(views.login_limit_key(long), f"name:{long}")

    async def test_only_the_latest_of_a_burst_is_checked(self):
        """Of three quick attempts the middle one is dropped with an empty 429 and no password check."""
        url = reverse("login")
        key = self.alice_key
        self.step = 0.0
        self.real_wait = 0.3  # Long enough for the third attempt to arrive while the second waits
        with (
            mock.patch("django.contrib.auth.forms.authenticate", return_value=None) as authenticate,
            self.assertLogs("web.views", "WARNING") as logs,
        ):
            first = await self.async_client.post(url, {"username": "alice", "password": "a"})
            second, third = await asyncio.gather(
                self.async_client.post(url, {"username": "alice", "password": "b"}),
                self.async_client.post(url, {"username": "alice", "password": "c"}),
            )
        # The two quick attempts may reach the gate in any order: the one that came first is dropped
        self.assertEqual(first.status_code, 200)
        (dropped,) = [response for response in (second, third) if response.status_code == 429]
        (checked,) = [response for response in (second, third) if response.status_code == 200]
        self.assertEqual(dropped.content, b"")
        passwords = [call.kwargs["password"] for call in authenticate.call_args_list]
        self.assertEqual(passwords, ["a", "c" if checked is third else "b"])
        self.assertEqual(
            logs.output,
            [
                f"WARNING:web.views:web: sign-in attempt for 'alice' ({key}) from 127.0.0.1 dropped for a newer one",
                f"WARNING:web.views:web: sign-in attempt for 'alice' ({key}) from 127.0.0.1 delayed by 1.0 s",
            ],
        )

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

    def test_signed_in_users_are_sent_on(self):
        """A signed-in user who opens the login page is sent to the topology, or to the page in next."""
        self.client.force_login(get_user_model().objects.get(username="alice"))
        url = reverse("login")
        self.assertRedirects(self.client.get(url), reverse("web:topology"), fetch_redirect_response=False)
        response = self.client.get(url, {"next": reverse("web:live")})
        self.assertRedirects(response, reverse("web:live"), fetch_redirect_response=False)
        # Another site in next is ignored
        response = self.client.get(url, {"next": "https://evil.example/"})
        self.assertRedirects(response, reverse("web:topology"), fetch_redirect_response=False)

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
