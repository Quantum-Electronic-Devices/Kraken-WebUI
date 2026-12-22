"""Tests of the admin page shells: access, navigation and the API URLs of the mount elements."""

from datetime import UTC, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from service.models import ServiceSettings, User
from service.tests.helpers import isolate_settings
from service.tests.test_mail import CONFIGURED

PAGES = ("web:admin", "web:admin-settings", "web:admin-backup", "web:admin-users")


class AdminPageTests(TestCase):
    """The admin pages are restricted to superusers."""

    # Created in setUpTestData()
    viewer: User
    editor: User
    admin: User

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.viewer = users.create_user("alice", password="pw-123456!")
        cls.editor = users.create_user("bob", password="pw-123456!", is_staff=True)
        cls.admin = users.create_user("carol", password="pw-123456!", is_staff=True, is_superuser=True)

    def test_anonymous_users_are_sent_to_the_login_page(self):
        """Anonymous users are redirected to the login page and back."""
        for name in PAGES:
            response = self.client.get(reverse(name))
            self.assertRedirects(response, f"{reverse('login')}?next={reverse(name)}", fetch_redirect_response=False)

    def test_other_users_get_403(self):
        """Viewers and editors are refused."""
        for user in (self.viewer, self.editor):
            self.client.force_login(user)
            for name in PAGES:
                self.assertEqual(self.client.get(reverse(name)).status_code, 403, (user, name))
        # The page tells why and who is signed in, and leads back
        response = self.client.get(reverse(PAGES[0]))
        self.assertContains(response, "<title>No access | Kraken</title>", status_code=403)
        self.assertContains(response, "Only administrators may use the admin pages.", status_code=403)
        self.assertContains(response, f"signed in as <strong>{self.editor.username}</strong> (editor)", status_code=403)
        self.assertContains(response, f'href="{reverse("web:topology")}">Back to the topology', status_code=403)

    def test_refusal_is_logged_without_a_traceback(self):
        """A user who opens an admin page is refused with one warning, not with the traceback of an error."""
        self.client.force_login(self.viewer)
        with self.assertLogs("django.request", "WARNING") as logs:
            response = self.client.get(reverse("web:admin-users"))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "No access to this page", status_code=403)
        [refused] = logs.records
        self.assertEqual(refused.getMessage(), "Forbidden: /admin/users/ (user alice, 127.0.0.1)")
        self.assertFalse(refused.exc_info)

    def test_admin_redirects_to_the_settings(self):
        """/admin/ opens the service settings. The Django admin app is not installed, so the path is free."""
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(reverse("web:admin")), reverse("web:admin-settings"))

    def test_settings_page(self):
        """The settings page carries the API URLs, the user count and the breadcrumbs."""
        self.client.force_login(self.admin)
        response = self.client.get(reverse("web:admin-settings"))
        self.assertContains(response, 'id="admin-settings"')
        self.assertContains(response, 'data-settings-url="/api/service/settings/"')
        self.assertContains(response, 'data-test-url="/api/service/settings/test/"')
        self.assertContains(response, 'data-users-page-url="/admin/users/"')
        self.assertContains(response, 'data-user-count="3"')
        self.assertContains(response, f'data-current-user-id="{self.admin.pk}"')
        self.assertContains(response, "js/pages/admin_settings.js")
        self.assertContains(response, "css/pages/admin.css")
        self.assertContains(response, '<a class="breadcrumbs__item" href="/admin/">Admin</a>')
        self.assertContains(response, 'aria-current="page">Service settings')
        self.assertContains(response, "<title>Service settings | Admin | Kraken</title>")
        self.assertContains(response, 'href="/admin/" aria-current="page" data-label="Admin">Admin</a>')
        self.assertContains(response, 'title="Your profile">carol</a><span data-header-role> · admin</span>')

    def test_settings_page_live_line(self):
        """
        The settings page is rendered with the "Live" line and the last change of the settings as data: the page adds
        it to the text, with the time in the time zone of the browser.
        """
        isolate_settings(self)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("web:admin-settings"))
        self.assertContains(response, 'role="status" title="Changes saved by other admins')
        self.assertContains(response, '">Live</p>')
        instance = ServiceSettings.load()
        instance.updated_at = datetime(2026, 12, 7, 13, 2, tzinfo=UTC)
        instance.updated_by = self.admin
        instance.save()
        response = self.client.get(reverse("web:admin-settings"))
        self.assertContains(
            response,
            'data-last-at="2026-12-07T13:02:00+00:00" data-last-user="carol">Live</p>',
        )

    def test_backup_page(self):
        """The backup page carries the URLs of the backup API, the largest file and whether there is a data database."""
        # pylint: disable=too-many-statements
        isolate_settings(self)
        self.client.force_login(self.admin)
        with override_settings(RESTORE_MAX_SIZE=4096, DATA_UPLOAD_MAX_MEMORY_SIZE=1024):
            response = self.client.get(reverse("web:admin-backup"))
        self.assertContains(response, 'id="admin-backup"')
        self.assertContains(response, 'data-config-url="/api/service/backup/config/"')
        self.assertContains(response, 'data-config-restore-url="/api/service/backup/config/restore/"')
        self.assertContains(response, 'data-sensors-url="/api/service/backup/sensors/"')
        self.assertContains(response, 'data-sensors-restore-url="/api/service/backup/sensors/restore/"')
        self.assertContains(response, 'data-max-file-size="4096"')
        self.assertContains(response, 'data-sensors-configured="false"')
        self.assertContains(response, "js/pages/admin_backup.js")
        self.assertContains(response, "<title>Backup | Admin | Kraken</title>")
        isolate_settings(self, {"DATABASE_HOST": "db.example.com"})
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=None):
            response = self.client.get(reverse("web:admin-backup"))
        self.assertContains(response, 'data-sensors-configured="true"')
        self.assertContains(response, 'data-max-file-size=""')

    def test_tabs(self):
        """Every admin page knows the pages of the tabs."""
        self.client.force_login(self.admin)
        for name in PAGES[1:]:
            response = self.client.get(reverse(name))
            for page in ("settings", "backup", "users"):
                self.assertContains(response, f'data-{page}-page-url="/admin/{page}/"')

    def test_users_page(self):
        """The users page carries the users API URL and the start page."""
        self.client.force_login(self.admin)
        response = self.client.get(reverse("web:admin-users"))
        self.assertContains(response, 'id="admin-users"')
        self.assertContains(response, 'data-users-url="/api/service/users/"')
        self.assertContains(response, 'data-settings-page-url="/admin/settings/"')
        self.assertContains(response, 'data-home-url="/"')  # Where the page goes after the own demotion
        self.assertContains(response, "js/pages/admin_users.js")
        self.assertContains(response, 'aria-current="page">Users and roles')
        # The users are followed live
        self.assertContains(response, 'role="status" title="Changes saved elsewhere, e.g. by another admin')
        self.assertContains(response, '">Live</p>')
        # The welcome email of a new user is offered while emails can be sent
        self.assertContains(response, 'data-mail-configured="false"')
        with override_settings(KRAKEN_EMAIL=CONFIGURED, KRAKEN_BASE_URL="https://kraken.example.com"):
            response = self.client.get(reverse("web:admin-users"))
        self.assertContains(response, 'data-mail-configured="true"')

    def test_admin_navigation_only_for_admins(self):
        """The header shows the "Admin" item to admins only, and the role of editors and admins."""
        self.client.force_login(self.editor)
        response = self.client.get(reverse("web:topology"))
        self.assertNotContains(response, 'href="/admin/"')
        self.assertContains(response, "bob</a><span data-header-role> · editor</span>")
        self.client.force_login(self.viewer)
        response = self.client.get(reverse("web:topology"))
        self.assertNotContains(response, 'href="/admin/"')
        self.assertNotContains(response, "alice ·")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("web:topology"))
        self.assertContains(
            response, '<a class="site-nav__link" data-nav="admin" href="/admin/" data-label="Admin">Admin</a>'
        )
