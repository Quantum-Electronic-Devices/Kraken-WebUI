"""Tests of the profile page: the name, the email address and the password of the signed-in user."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import User  # pylint: disable=imported-auth-user  # For the type hints
from django.test import TestCase, override_settings
from django.urls import reverse

from service.tests.helpers import DEFAULT_WEB, isolate_settings

PASSWORD = "Correct-Horse-42!"
NEW_PASSWORD = "Another-Horse-17!"


@override_settings(KRAKEN_WEB=DEFAULT_WEB)
class ProfileTests(TestCase):
    """Users change their own name, email address and password."""

    # Created in setUpTestData()
    alice: User
    bob: User

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.alice = users.create_user("alice", email="alice@example.com", password=PASSWORD, first_name="Alice")
        cls.bob = users.create_user("bob", email="Bob@Example.com", password=PASSWORD)

    def setUp(self):
        isolate_settings(self)
        self.client.force_login(self.alice)
        self.url = reverse("profile")

    def save(self, **values):
        """Send the profile form and return the response."""
        data = {"form": "profile", "first_name": "Alice", "last_name": "", "email": "alice@example.com", **values}
        return self.client.post(self.url, data)

    def change_password(self, **values):
        """Send the password form and return the response."""
        data = {"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD, **values}
        return self.client.post(self.url, {"form": "password", **data})

    def test_requires_login(self):
        """Anonymous users are sent to the login page."""
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}", fetch_redirect_response=False)

    def test_methods(self):
        """Only GET and POST are allowed."""
        self.assertEqual(self.client.put(self.url).status_code, 405)

    def test_page(self):
        """The page shows the current values; the username in the site header links to it."""
        response = self.client.get(self.url)
        self.assertContains(response, "<title>Profile | Kraken</title>")
        self.assertContains(response, "Only an admin can change the username and the role.")
        # The read-only account panel: the username, the role and the dates
        self.assertContains(response, '<dt>Username</dt><dd class="mono">alice</dd>')
        self.assertContains(response, '<span class="tag role-tag--viewer">viewer</span>')
        self.assertContains(response, "<dt>Last sign-in</dt><dd>")
        self.assertContains(response, "css/pages/admin.css")
        self.assertContains(response, 'name="first_name" value="Alice" autocomplete="given-name"')
        self.assertContains(response, 'name="last_name" value="" autocomplete="family-name"')
        self.assertContains(response, 'type="email" name="email" value="alice@example.com" autocomplete="email"')
        self.assertContains(response, 'name="old_password" autocomplete="current-password" required>')
        self.assertContains(response, "css/pages/profile.css")
        self.assertContains(response, 'href="/accounts/profile/" title="Your profile" aria-current="page">alice</a>')
        self.assertNotContains(response, "aria-invalid")
        self.assertNotContains(response, "alert--")
        # Other pages link the username without marking it as the current page
        response = self.client.get(reverse("web:topology"))
        self.assertContains(response, 'href="/accounts/profile/" title="Your profile">alice</a>')

    def test_save(self):
        """The values are stripped and stored; the page confirms the change after the redirect."""
        with self.assertLogs("web.views", "INFO") as logs:
            response = self.save(first_name=" Alice ", last_name=" Liddell ", email=" ALICE@example.org ")
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(logs.output, ["INFO:web.views:web: alice changed their profile: last_name, email"])
        self.alice.refresh_from_db()
        self.assertEqual(
            (self.alice.first_name, self.alice.last_name, self.alice.email), ("Alice", "Liddell", "ALICE@example.org")
        )
        response = self.client.get(self.url)
        self.assertContains(response, "alert--success")
        self.assertContains(response, "Your profile was saved.")
        self.assertNotContains(self.client.get(self.url), "Your profile was saved.")

    def test_save_without_changes(self):
        """Saving unchanged values changes nothing."""
        with self.assertNoLogs("web.views", "INFO"):
            response = self.save()
        self.assertContains(self.client.get(response["Location"]), "Nothing changed.")

    def test_email_is_optional(self):
        """The email address can be removed."""
        self.save(email="")
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "")

    def test_own_email_in_another_case(self):
        """Users may change the case of their own address."""
        self.assertEqual(self.save(email="Alice@Example.COM").status_code, 302)

    def test_email_of_another_user(self):
        """The address of another user is refused, ignoring the case."""
        response = self.save(email="bob@example.com", last_name="Liddell")
        self.assertContains(response, "The email address is already used by &#x27;bob&#x27;.")
        self.assertContains(response, 'value="bob@example.com" autocomplete="email" autocapitalize="none"')
        self.assertContains(response, 'aria-invalid="true"', count=1)
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.last_name, self.alice.email), ("", "alice@example.com"))

    def test_invalid_values(self):
        """The values are validated like those of the admin settings."""
        response = self.save(email="not an address", first_name="x" * 151)
        self.assertContains(response, "Enter a valid email address.")
        self.assertContains(response, "At most 150 characters are allowed.")
        self.assertContains(response, 'aria-invalid="true"', count=2)

    def test_change_password(self):
        """Changing the password keeps the user signed in."""
        with self.assertLogs("web.views", "INFO") as logs:
            response = self.change_password()
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(logs.output, ["INFO:web.views:web: alice changed their password"])
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(NEW_PASSWORD))
        response = self.client.get(self.url)
        self.assertContains(response, "Your password was changed.")

    def test_wrong_old_password(self):
        """The current password is required."""
        response = self.change_password(old_password="wrong")
        self.assertContains(response, "Your old password was entered incorrectly.")
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(PASSWORD))

    def test_weak_or_mismatched_password(self):
        """The new password must pass the password validators and be entered twice."""
        response = self.change_password(new_password1="12345678", new_password2="12345678")
        self.assertContains(response, "This password is too common.")
        response = self.change_password(new_password2="something-else-42")
        self.assertContains(response, "The two password fields didn’t match.")
        # The values of the password fields are never sent back
        self.assertNotContains(response, NEW_PASSWORD)

    def test_passwords_are_hidden_from_error_reports(self):
        """The password fields are marked as sensitive."""
        response = self.change_password()
        self.assertEqual(
            response.wsgi_request.sensitive_post_parameters,  # type: ignore[attr-defined]
            ("old_password", "new_password1", "new_password2"),
        )
