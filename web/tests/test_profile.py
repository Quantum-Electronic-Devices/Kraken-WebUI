"""Tests of the profile page: the name, the email address and the password of the signed-in user."""

import json
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core import ratelimit
from service import verification
from service.models import User
from service.password_change import nonce_is_valid, password_nonce
from service.roles import role_of
from service.tests.helpers import DEFAULT_WEB, isolate_settings
from service.tests.test_mail import CONFIGURED, run_now
from service.users import PASSWORD_INCORRECT, PASSWORD_TRIES_EXCEEDED, last_change
from web import forms, views

PASSWORD = "Correct-Horse-42!"
NEW_PASSWORD = "Another-Horse-17!"


@override_settings(KRAKEN_WEB=DEFAULT_WEB)
class ProfileTestCase(TestCase):
    """Alice is signed in and sends the form of her profile page."""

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
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        self.client.force_login(self.alice)
        self.url = reverse("profile")

    def save(self, base=None, **values):
        """
        Send the form with the values the page was loaded with (`base`, default: the stored ones) and return the
        response.
        """
        base = base or {"first_name": "Alice", "last_name": "", "email": "alice@example.com"}
        data = {
            "current_password": PASSWORD,
            "password_nonce": password_nonce(get_user_model().objects.get(pk=self.alice.pk)),
            **base,
            **values,
            **{f"base_{name}": value for name, value in base.items()},
        }
        return self.client.post(self.url, data)

    def change_password(self, **values):
        """Send the form with a new password and return the response."""
        passwords = {"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
        return self.save(**{**passwords, **values})

    def change_elsewhere(self, **values):
        """Change the stored values, like an admin does while the page is open."""
        get_user_model().objects.filter(pk=self.alice.pk).update(**values)


class ProfileTests(ProfileTestCase):
    """Users change their own name, email address and password."""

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
        # The read-only account panel: the username, the role and the dates
        self.assertContains(response, '<dt>Username</dt><dd class="mono" id="profile-username">alice</dd>')
        self.assertContains(response, '<span id="profile-role" class="tag role-tag--viewer">viewer</span>')
        self.assertContains(response, "<dt>Last sign-in</dt><dd>")
        self.assertContains(response, "css/pages/admin.css")
        self.assertContains(response, 'name="first_name" value="Alice" autocomplete="given-name"')
        self.assertContains(response, 'name="last_name" value="" autocomplete="family-name"')
        self.assertContains(response, 'type="email" name="email" value="alice@example.com" autocomplete="email"')
        self.assertContains(response, 'name="old_password" autocomplete="current-password">')
        self.assertContains(response, "css/pages/profile.css")
        # One form, the values it was loaded with are the base of the three-way merge
        self.assertContains(response, "Save changes</button>", count=1)
        self.assertContains(response, 'name="base_email" value="alice@example.com"')
        # The changes saved meanwhile are merged into the form live
        self.assertContains(response, '<form id="profile-form"')
        self.assertContains(response, 'id="live-line"')
        self.assertContains(response, "js/pages/profile.js")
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
        # The result is shown next to the save button, once
        # Without an SMTP server, the new address cannot be confirmed
        self.assertContains(
            response, '<span class="admin-status" role="status">Saved · the email is not confirmed</span>'
        )
        self.assertNotContains(self.client.get(self.url), "Saved · ")

    def test_last_change_of_the_accounts(self):
        """A saved profile or password counts as a change of the user accounts, saving nothing does not."""
        self.save()
        self.assertIsNone(last_change()["updated_at"])
        self.save(last_name="Liddell")
        self.assertEqual(last_change()["updated_by"], "alice")

    def test_save_without_changes(self):
        """Saving unchanged values changes nothing."""
        with self.assertNoLogs("web.views", "INFO"):
            response = self.save()
        self.assertContains(self.client.get(response["Location"]), "No changes to save")

    def test_email_is_optional(self):
        """The email address can be removed."""
        self.save(email="")
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "")

    def test_own_email_in_another_case(self):
        """Users may change the case of their own address, with the password like for any new address."""
        self.assertEqual(self.save(email="Alice@Example.COM").status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "Alice@Example.COM")

    def test_email_of_another_user(self):
        """The address of another user is refused, ignoring the case."""
        response = self.save(email="bob@example.com", last_name="Liddell")
        self.assertContains(response, "The email address is already used by another user.")
        self.assertNotContains(response, "&#x27;bob&#x27;")  # Not the username of the other user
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

    def test_email_without_control_characters(self):
        """An address with a control character, e.g. the start of a terminal sequence, is refused."""
        response = self.save(email='"a\x1b[2J"@example.com')
        self.assertContains(response, "Email addresses cannot contain control characters.")
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "alice@example.com")

    def test_names_without_control_characters(self):
        """A name with a line break or another control character is refused; surrounding whitespace is removed."""
        response = self.save(first_name="Alice\nDear customer", last_name="A\u202eZ")
        self.assertContains(response, "Names cannot contain line breaks or control characters.", count=2)
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.first_name, self.alice.last_name), ("Alice", ""))
        self.save(first_name=" Alice\n", last_name="Mohammad\u200cZadeh")  # A zero-width non-joiner is allowed
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.first_name, self.alice.last_name), ("Alice", "Mohammad\u200cZadeh"))

    def test_change_password(self):
        """Changing the password keeps the user signed in."""
        with self.assertLogs("web.views", "INFO") as logs:
            response = self.change_password()
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(logs.output, ["INFO:web.views:web: alice changed their password"])
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(NEW_PASSWORD))
        response = self.client.get(self.url)
        self.assertContains(response, "Saved, the password was changed")

    def test_wrong_old_password(self):
        """The current password is required."""
        response = self.change_password(old_password="wrong")
        self.assertContains(response, "Your old password was entered incorrectly.")
        self.assertContains(response, "Not saved: correct the marked fields.")
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(PASSWORD))

    def test_old_password_limit(self):
        """
        The old password is checked at most 5 times per user in 15 minutes, also when it is correct, so that the form
        cannot be used to guess the password.
        """
        response = self.change_password()  # Correct: counts as well
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        for _ in range(4):
            response = self.change_password(old_password="wrong")
            self.assertContains(response, "Your old password was entered incorrectly.")
        # The sixth check is refused, even with the right password, which is not checked then
        passwords = {"old_password": NEW_PASSWORD, "new_password1": PASSWORD, "new_password2": PASSWORD}
        with mock.patch.object(User, "check_password") as check_password:
            response = self.change_password(**passwords)
        check_password.assert_not_called()
        self.assertContains(response, "Too many password attempts. Try again later.")
        self.assertNotContains(response, "Your old password was entered incorrectly.")
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(NEW_PASSWORD))
        # A new email address shares the limit
        response = self.save(email="ally@example.com", current_password=NEW_PASSWORD)
        self.assertContains(response, "Too many password attempts. Try again later.")
        # The limit is per user, and a save without a new password checks none
        response = self.save(last_name="Liddell")
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.client.force_login(self.bob)
        response = self.change_password(password_nonce=password_nonce(self.bob))
        self.assertRedirects(response, self.url, fetch_redirect_response=False)

    def test_invalid_new_password_costs_no_check(self):
        """
        An invalid new password (too common, or the two fields differ) does not trigger the limit: the old password is
        only checked, and counted, once the new one is valid. After more invalid saves than the limit allows, all 5
        checks are still left.
        """
        weak = {"old_password": "wrong", "new_password1": "12345678", "new_password2": "12345678"}
        mismatched = {"old_password": "wrong", "new_password2": "something-else-42"}
        with mock.patch.object(User, "check_password") as check_password:
            for _ in range(6):
                response = self.change_password(**weak)
                self.assertContains(response, "This password is too common.")
                self.assertNotContains(response, "Too many password attempts.")
                response = self.change_password(**mismatched)
                self.assertContains(response, "The two password fields didn’t match.")
                self.assertNotContains(response, "Too many password attempts.")
        check_password.assert_not_called()
        self.assertNotContains(response, "Your old password was entered incorrectly.")
        # The whole limit is left: 5 checks of a wrong old password, then the sixth is refused
        for _ in range(5):
            response = self.change_password(old_password="wrong")
            self.assertContains(response, "Your old password was entered incorrectly.")
            self.assertNotContains(response, "Too many password attempts.")
        response = self.change_password(old_password="wrong")
        self.assertContains(response, "Too many password attempts. Try again later.")

    def test_nothing_is_saved_while_a_field_is_invalid(self):
        """A wrong password keeps the name from being saved, and an invalid email the password."""
        self.change_password(old_password="wrong", last_name="Liddell")
        response = self.change_password(email="not an address")
        self.assertContains(response, "Enter a valid email address.")
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.last_name, "")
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
            ("old_password", "new_password1", "new_password2", "current_password"),
        )


class EmailPasswordTests(ProfileTestCase):
    """A new email address needs the current password, so that an unattended session cannot be taken over."""

    def assert_not_saved(self, response, error):
        """The page shows `error` below the current password and the address is not changed."""
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'<span class="field__error">{error}</span>', html=True)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "alice@example.com")

    def test_password_is_needed(self):
        """Without the password or with a wrong one, a new address is not saved, nor the other values."""
        self.assert_not_saved(self.save(email="mallory@example.com", current_password=""), forms.PASSWORD_REQUIRED)
        response = self.save(email="mallory@example.com", last_name="Liddell", current_password="wrong")
        self.assert_not_saved(response, PASSWORD_INCORRECT)
        self.assertEqual(self.alice.last_name, "")
        # The password is never sent back
        self.assertNotContains(response, "wrong")
        self.assertEqual(self.save(email="mallory@example.com").status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "mallory@example.com")

    def test_other_changes_need_no_password(self):
        """The name and removing the address need no password."""
        for values in ({"last_name": "Liddell"}, {"email": ""}):
            with self.subTest(values=values):
                self.alice.refresh_from_db()
                base = {name: getattr(self.alice, name) for name in ("first_name", "last_name", "email")}
                self.assertEqual(self.save(base=base, current_password="", **values).status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.last_name, self.alice.email), ("Liddell", ""))

    def test_address_in_another_case_needs_the_password(self):
        """The own address in another case is another address (the part before the @ is case-sensitive, RFC 5321)."""
        response = self.save(email="ALICE@example.com", current_password="")
        self.assert_not_saved(response, forms.PASSWORD_REQUIRED)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "alice@example.com")

    def test_address_changed_meanwhile(self):
        """An address someone else changed while the page was open is taken without the password."""
        self.change_elsewhere(email="alice@example.org")
        self.assertEqual(self.save(last_name="Liddell", current_password="").status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.email, "alice@example.org")

    def test_wrong_password_reveals_nothing(self):
        """Without the right password the new address is neither checked nor counted as an email change."""
        for _ in range(4):
            response = self.save(email=self.bob.email, current_password="wrong")
            self.assert_not_saved(response, PASSWORD_INCORRECT)
            self.assertNotContains(response, forms.EMAIL_IN_USE)
            self.assertNotContains(response, forms.EMAIL_CHANGES_LIMIT)

    def test_password_checks_are_limited(self):
        """The password is checked at most five times per user and window, also a correct one."""
        for _ in range(5):
            self.assert_not_saved(self.save(email="mallory@example.com", current_password="wrong"), PASSWORD_INCORRECT)
        self.assert_not_saved(self.save(email="mallory@example.com"), PASSWORD_TRIES_EXCEEDED)
        # Another user has tries of their own
        self.client.force_login(self.bob)
        base = {"first_name": "", "last_name": "", "email": self.bob.email}
        self.assertEqual(self.save(base=base, email="robert@example.com").status_code, 302)

    def test_invalid_saves_cost_no_check(self):
        """
        A malformed address or another invalid field is shown without checking the password, so that neither counts
        against the password checks nor as an email change; only a missing password is shown with them.
        """
        attempts = [{"email": "not an address", "current_password": "wrong"}] * 5
        attempts += [{"email": "mallory@example.com", "first_name": "x" * 151}] * 5
        attempts += [{"email": self.bob.email, "first_name": "x" * 151}]
        with mock.patch.object(get_user_model(), "check_password", autospec=True) as check_password:
            for values in attempts:
                response = self.save(**values)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, PASSWORD_INCORRECT)
                self.assertNotContains(response, forms.EMAIL_IN_USE)  # The address of Bob is not checked
            self.assertContains(response, "At most 150 characters are allowed.")
            self.assertContains(self.save(email="not an address"), "Enter a valid email address.")
            response = self.save(email="mallory@example.com", first_name="x" * 151, current_password="")
            self.assertContains(response, forms.PASSWORD_REQUIRED)
        check_password.assert_not_called()
        self.assertEqual(self.save(email="mallory@example.com").status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.first_name, self.alice.email), ("Alice", "mallory@example.com"))

    def test_failed_saves_cost_no_check(self):
        """
        A save with a failed password change checks no current password for the new address, and a save with an
        invalid profile field checks no old password: only a save that would otherwise succeed costs checks.
        """
        new_address = {"email": "mallory@example.com", "current_password": PASSWORD}
        weak = {"old_password": PASSWORD, "new_password1": "12345678", "new_password2": "12345678"}
        with mock.patch.object(
            get_user_model(), "check_password", autospec=True, side_effect=lambda user, raw: raw == PASSWORD
        ) as check_password:
            # A weak new password: neither password is checked
            for _ in range(6):
                self.assertContains(self.save(**new_address, **weak), "This password is too common.")
            check_password.assert_not_called()
            # A wrong old password: only the old one is checked, the current password of the address is not
            response = self.change_password(**new_address, old_password="wrong")
            self.assertContains(response, "Your old password was entered incorrectly.")
            self.assertEqual([call.args[1] for call in check_password.call_args_list], ["wrong"])
            # An invalid name: the old password of the password change is not checked
            check_password.reset_mock()
            self.assertContains(self.change_password(first_name="x" * 151), "At most 150 characters are allowed.")
            check_password.assert_not_called()
        # 1 of the 5 checks is used: 4 are left
        for _ in range(4):
            self.assertNotContains(
                self.save(**new_address | {"current_password": "wrong"}), "Too many password attempts."
            )
        self.assertContains(self.save(**new_address | {"current_password": "wrong"}), "Too many password attempts.")

    def test_api(self):
        """The page gets the error of the password below its field."""
        body = {
            "first_name": "Alice",
            "last_name": "",
            "email": "mallory@example.com",
            **{f"base_{name}": value for name, value in self.alice_base().items()},
            "current_password": "wrong",
        }
        response = self.client.patch(reverse("profile-api"), json.dumps(body), content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"]["errors"], {"current_password": [PASSWORD_INCORRECT]})

    def test_page(self):
        """The page has the field, which the script shows only while the address is changed."""
        response = self.client.get(self.url)
        self.assertContains(response, 'name="current_password"')
        self.assertContains(response, "Needed to change the email address.")

    @staticmethod
    def alice_base():
        """The stored values of Alice, the base of the merge."""
        return {"first_name": "Alice", "last_name": "", "email": "alice@example.com"}


class ProfileMergeTests(ProfileTestCase):
    """The values are merged three-way with the changes someone else made while the page was open."""

    def test_takes_changes_made_meanwhile(self):
        """A field the user did not change takes the value someone else saved meanwhile; the user's changes are kept."""
        self.change_elsewhere(last_name="Liddell")
        response = self.save(first_name="Alicia")
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.first_name, self.alice.last_name), ("Alicia", "Liddell"))
        self.assertContains(
            self.client.get(response["Location"]), "Saved · changed meanwhile by someone else: last name"
        )

    def test_same_change_meanwhile(self):
        """The same value saved by someone else is no conflict."""
        self.change_elsewhere(last_name="Liddell")
        self.assertEqual(self.save(last_name="Liddell").status_code, 302)

    def test_conflict(self):
        """
        A field both changed differently is not saved and names the current value; the page then sends the current
        value as its base, so saving again keeps the user's value.
        """
        self.change_elsewhere(last_name="Liddell", email="")
        response = self.save(last_name="Pleasance", email="alice@example.org")
        self.assertContains(response, "Changed meanwhile to “Liddell”. Save again to replace it with your value.")
        self.assertContains(response, "Changed meanwhile to empty. Save again to replace it with your value.")
        self.assertContains(response, 'name="base_last_name" value="Liddell"')
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.last_name, self.alice.email), ("Liddell", ""))
        response = self.save(
            base={"first_name": "Alice", "last_name": "Liddell", "email": ""},
            last_name="Pleasance",
            email="alice@example.org",
        )
        self.assertEqual(response.status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.last_name, self.alice.email), ("Pleasance", "alice@example.org"))

    def test_conflict_shows_the_merged_values(self):
        """While a conflict is shown, the fields that took a value changed meanwhile show it."""
        self.change_elsewhere(first_name="Alicia", last_name="Liddell")
        response = self.save(last_name="Pleasance")
        self.assertContains(response, 'name="first_name" value="Alicia"')
        self.assertContains(response, 'name="last_name" value="Pleasance"')

    def test_without_base(self):
        """A form without the values the page was loaded with is saved as it is."""
        self.change_elsewhere(last_name="Liddell")
        self.client.post(self.url, {"first_name": "Alice", "last_name": "", "email": "alice@example.com"})
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.last_name, "")


class PasswordNonceTests(ProfileTestCase):
    """A new password needs the nonce of the page, which is void once the password or the active flag changes."""

    def during_save(self, **values):
        """Let an admin change the stored values right before the save takes its turn."""
        turn = views.admin_change

        def admin_first():
            self.change_elsewhere(**values)
            return turn()

        patcher = mock.patch("web.views.admin_change", side_effect=admin_first)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_refused(self, response, password):
        """The new password was refused, `password` is still the stored one."""
        self.assertContains(response, forms.ACCOUNT_CHANGED)
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(password))

    def test_role(self):
        """A new password keeps the role an admin set at the same moment."""
        self.change_elsewhere(is_staff=True, is_superuser=True)
        self.during_save(is_staff=False, is_superuser=False)
        self.assertRedirects(self.change_password(), self.url)
        self.alice.refresh_from_db()
        self.assertEqual(role_of(self.alice), "viewer")
        self.assertTrue(self.alice.check_password(NEW_PASSWORD))

    def test_deactivated(self):
        """An account deactivated at the same moment stays deactivated and keeps its password."""
        self.during_save(is_active=False)
        self.assert_refused(self.change_password(), PASSWORD)
        self.assertFalse(self.alice.is_active)

    def test_password_of_the_admin(self):
        """The password an admin hands out wins: whoever took the account over must lose access."""
        self.during_save(password=make_password("Handed-Out-Horse-5!"))
        self.assert_refused(self.change_password(), "Handed-Out-Horse-5!")

    def test_deleted(self):
        """An account deleted at the same moment is not created again."""
        nonce = password_nonce(self.alice)
        get_user_model().objects.filter(pk=self.alice.pk).delete()
        self.assertFalse(nonce_is_valid(self.alice, nonce))

    def test_wrong_nonce(self):
        """Without the nonce, or with the one of another account, the password is not changed."""
        for nonce in ("", password_nonce(self.bob)):
            self.assert_refused(self.change_password(password_nonce=nonce), PASSWORD)

    def test_page(self):
        """The page has the nonce; the other fields are saved without it."""
        self.assertContains(self.client.get(self.url), f'name="password_nonce" value="{password_nonce(self.alice)}"')
        self.assertRedirects(self.save(first_name="Ally", password_nonce=""), self.url)


class ProfileApiTests(ProfileTestCase):
    """The page saves the form with ``PATCH api/profile/`` without leaving the page."""

    def setUp(self):
        super().setUp()
        self.api_url = reverse("profile-api")

    def patch(self, body):
        """Send the fields as JSON and return the response."""
        return self.client.patch(self.api_url, json.dumps(body), content_type="application/json")

    def fields(self, **values):
        """The fields of the page loaded with the stored values, with `values` entered."""
        base = {"first_name": "Alice", "last_name": "", "email": "alice@example.com"}
        passwords = dict.fromkeys(("old_password", "new_password1", "new_password2"), "") | {
            "current_password": PASSWORD,
            "password_nonce": password_nonce(self.alice),
        }
        return {**base, **{f"base_{name}": value for name, value in base.items()}, **passwords, **values}

    def test_save(self):
        """The result and the current values, which include the changes made meanwhile."""
        self.change_elsewhere(email="alice@example.org")
        response = self.patch(self.fields(last_name="Liddell"))
        self.assertEqual(
            response.json(),
            {
                "message": "Saved · changed meanwhile by someone else: email",
                "values": {"first_name": "Alice", "last_name": "Liddell", "email": "alice@example.org"},
                "email_verified": True,
                "password_changed": False,
                "password_nonce": password_nonce(self.alice),
            },
        )
        self.assertEqual(
            self.patch(
                self.fields(**response.json()["values"])
                | {f"base_{name}": value for name, value in response.json()["values"].items()}
            ).json()["message"],
            "No changes to save",
        )

    def test_fields_left_out_keep_their_value(self):
        """A request with some of the profile fields changes only these: the others are not cleared."""
        response = self.patch({"last_name": "Liddell", "first_name": None})
        self.assertEqual(
            response.json()["values"], {"first_name": "Alice", "last_name": "Liddell", "email": "alice@example.com"}
        )
        self.alice.refresh_from_db()
        self.assertEqual(
            (self.alice.first_name, self.alice.last_name, self.alice.email), ("Alice", "Liddell", "alice@example.com")
        )
        self.assertEqual(self.patch({}).json()["message"], "No changes to save")

    def test_change_password(self):
        """The password is changed and the session kept, with a new key."""
        key = self.client.session.session_key
        response = self.patch(
            self.fields(old_password=PASSWORD, new_password1=NEW_PASSWORD, new_password2=NEW_PASSWORD)
        )
        self.assertEqual(response.json()["message"], "Saved, the password was changed")
        self.assertTrue(response.json()["password_changed"])
        self.assertNotEqual(self.client.session.session_key, key)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.alice.refresh_from_db()
        self.assertEqual(response.json()["password_nonce"], password_nonce(self.alice))

    def test_errors(self):
        """Nothing is saved; the errors per field, the values to show and the new base of the merge."""
        self.change_elsewhere(last_name="Liddell", first_name="Alicia")
        response = self.patch(
            self.fields(
                first_name="Ally",
                email="bob@example.com",
                old_password="wrong",
                new_password1=NEW_PASSWORD,
                new_password2=NEW_PASSWORD,
            )
        )
        self.assertEqual(response.status_code, 422)
        body = response.json()
        self.assertEqual(body["error"], "Not saved: correct the marked fields.")
        self.assertEqual(
            body["details"],
            {
                "errors": {
                    "first_name": ["Changed meanwhile to “Alicia”. Save again to replace it with your value."],
                    # The old password and the address are not checked while another field is invalid, see
                    # test_failed_saves_cost_no_check and test_email_changes_are_limited
                },
                "values": {"first_name": "Ally", "last_name": "Liddell", "email": "bob@example.com"},
                "merged": ["last_name"],
                "base": {"first_name": "Alicia", "last_name": "Liddell", "email": "alice@example.com"},
            },
        )
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(PASSWORD))

    def test_email_changes_are_limited(self):
        """
        A user may try 3 new addresses per hour: the answer tells whether an address is used by another user. A request
        with another invalid field does not check or count the address. The own address is not counted; in another case
        it is another address and counts.
        """

        def email_error(email, **values):
            self.alice.refresh_from_db()
            base = {name: getattr(self.alice, name) for name in ("first_name", "last_name", "email")}
            fields = self.fields(**(base | {"email": email} | values)) | {f"base_{name}": base[name] for name in base}
            return self.patch(fields).json().get("details", {}).get("errors", {}).get("email")

        for _ in range(3):
            self.assertIsNone(email_error("bob@example.com", first_name="x" * 151))  # Never saved, nor counted
        self.assertEqual(email_error("bob@example.com"), ["The email address is already used by another user."])
        self.assertIsNone(email_error("free0@example.com"))
        self.assertIsNone(email_error("free0@example.com"))  # The own address: not counted
        self.assertIsNone(email_error("FREE0@example.com"))  # Another case: another address, counted
        self.assertEqual(email_error("bob@example.com"), ["Too many email changes. Try again later."])
        self.assertEqual(email_error("free0@example.com"), ["Too many email changes. Try again later."])
        self.assertIsNone(email_error("FREE0@example.com", first_name="Ally"))  # Other changes are not limited
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.first_name, self.alice.email), ("Ally", "FREE0@example.com"))

    def test_invalid_requests(self):
        """Anonymous requests get 401, other methods 405, a body that is no JSON object 400."""
        self.assertEqual(self.client.get(self.api_url).status_code, 405)
        response = self.client.patch(self.api_url, "[]", content_type="application/json")
        self.assertEqual(response.json(), {"error": "The request body must be a JSON object."})
        # Values that are no strings are left out
        self.assertEqual(self.patch(self.fields(last_name=5)).json()["message"], "No changes to save")
        self.client.logout()
        self.assertEqual(self.patch(self.fields()).status_code, 401)

    def test_passwords_are_hidden_from_error_reports(self):
        """The password fields are marked as sensitive."""
        response = self.patch(self.fields())
        self.assertEqual(
            response.wsgi_request.sensitive_post_parameters,  # type: ignore[attr-defined]
            ("old_password", "new_password1", "new_password2", "current_password"),
        )


@override_settings(KRAKEN_EMAIL=CONFIGURED, KRAKEN_BASE_URL="https://kraken.example.com")
class EmailConfirmationTests(ProfileTestCase):
    """An address a user enters is confirmed with a link mailed to it."""

    def setUp(self):
        super().setUp()
        mail.outbox.clear()
        patcher = mock.patch("service.mail.run_in_background", side_effect=run_now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.confirmation_url = reverse("profile-confirmation")

    def api_save(self, **values):
        """Save with the API of the page."""
        base = {"first_name": "Alice", "last_name": "", "email": "alice@example.com"}
        data = {
            "current_password": PASSWORD,
            **base,
            **values,
            **{f"base_{name}": value for name, value in base.items()},
        }
        return self.client.patch(reverse("profile-api"), json.dumps(data), content_type="application/json")

    def test_new_address(self):
        """A new address is not confirmed until the link is opened; the link is mailed to it."""
        response = self.api_save(email="new@example.com")
        self.assertEqual(response.json()["message"], "Saved · open the link sent to new@example.com to confirm it")
        self.assertFalse(response.json()["email_verified"])
        (sent,) = mail.outbox
        self.assertEqual(sent.to, ["new@example.com"])
        # The token embeds the second it was signed in, so a token signed now may differ: open the mailed link itself
        mailed = re.search(r"\nhttps://kraken\.example\.com(/accounts/confirm-email/[^/\s]+/)\n", str(sent.body))
        assert mailed is not None
        link = mailed.group(1)
        page = self.client.get(self.url)
        self.assertContains(page, 'data-verified="false"')
        self.assertContains(page, "Not confirmed yet: open the link sent to new@example.com.")
        # The link works without signing in. Opening it only shows the button, as mail scanners open links, too
        self.client.logout()
        response = self.client.get(link)
        self.assertContains(response, '<span class="mono">new@example.com</span> is your email address for Kraken.')
        self.assertContains(response, 'type="submit">Confirm</button>')
        self.assertNotContains(response, "is confirmed")
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.alice.pk)))
        with self.assertLogs("web.views", "INFO") as logs:
            response = self.client.post(link)
        self.assertEqual(logs.output, ["INFO:web.views:web: alice confirmed their email address"])
        self.assertContains(response, "new@example.com is confirmed. Thank you.")
        self.assertContains(response, f'href="{reverse("login")}"')
        # Opened again, the link tells that the address is confirmed
        self.assertContains(self.client.get(link), "new@example.com is confirmed. Thank you.")
        self.client.force_login(self.alice)
        page = self.client.get(self.url)
        self.assertContains(page, 'data-verified="true"')
        self.assertContains(page, '<span class="profile-verification__state">Confirmed</span>')

    def test_address_in_another_case(self):
        """
        The own address in another case needs the password and is not confirmed until the link is opened: the part
        before the @ is case-sensitive (RFC 5321).
        """
        response = self.api_save(email="Alice@example.com")
        self.assertEqual(response.json()["message"], "Saved · open the link sent to Alice@example.com to confirm it")
        self.assertFalse(response.json()["email_verified"])
        (sent,) = mail.outbox
        self.assertEqual(sent.to, ["Alice@example.com"])
        self.alice.refresh_from_db()
        self.assertFalse(verification.is_verified(self.alice))

    def test_removed_address(self):
        """Without an address, there is nothing to confirm."""
        verification.set_verified(self.alice, False)
        response = self.api_save(email="")
        self.assertTrue(response.json()["email_verified"])
        self.assertEqual(mail.outbox, [])
        self.assertContains(self.client.get(self.url), 'id="email-verification" data-url')

    def test_invalid_link(self):
        """A void link confirms nothing, opened or with the button; a signed-in user is sent to the profile page."""
        link = reverse("confirm-email", args=["void"])
        for response in (self.client.get(link), self.client.post(link)):
            self.assertContains(response, "This link is invalid, has expired or the email address was changed since.")
            self.assertContains(response, f'href="{self.url}"')
            self.assertNotContains(response, "<form")
        self.assertEqual(self.client.put(link).status_code, 405)
        # The link of an address that changed since confirms nothing either
        verification.set_verified(self.alice, False)
        link = reverse("confirm-email", args=[verification.make_token(self.alice)])
        self.change_elsewhere(email="other@example.com")
        self.assertContains(self.client.post(link), "This link is invalid, has expired or the email address was")
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.alice.pk)))

    def test_button_needs_csrf_token(self):
        """The button is protected against cross-site requests."""
        verification.set_verified(self.alice, False)
        link = reverse("confirm-email", args=[verification.make_token(self.alice)])
        client = Client(enforce_csrf_checks=True)
        self.assertContains(client.get(link), 'name="csrfmiddlewaretoken"')
        self.assertEqual(client.post(link).status_code, 403)
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.alice.pk)))

    def test_send_again(self):
        """The link can be mailed again while the address is not confirmed, up to the limit of the address."""
        self.assertEqual(self.client.post(self.confirmation_url).status_code, 409)  # Confirmed already
        verification.set_verified(self.alice, False)
        with self.assertLogs("web.views", "INFO"):
            response = self.client.post(self.confirmation_url)
        self.assertEqual(response.json(), {"message": "Sent the link to alice@example.com"})
        self.client.post(self.confirmation_url)
        self.client.post(self.confirmation_url)
        with self.assertLogs("service.verification", "WARNING"):
            response = self.client.post(self.confirmation_url)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"], "Cannot send the link now. Try again later or ask an admin.")
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(self.client.get(self.confirmation_url).status_code, 405)
        self.change_elsewhere(email="")
        self.assertEqual(self.client.post(self.confirmation_url).status_code, 409)
        self.client.logout()
        self.assertEqual(self.client.post(self.confirmation_url).status_code, 401)
