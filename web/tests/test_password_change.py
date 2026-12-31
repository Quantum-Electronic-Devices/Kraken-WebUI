"""Tests of the password an admin set, which the user must change after signing in (service.password_change)."""

import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import reverse

from service.models import UserProfile
from service.password_change import (
    MUST_CHANGE_PASSWORD,
    SESSION_FLAG,
    must_change_password,
    password_nonce,
    set_must_change_password,
)
from web import forms
from web.tests.test_profile import NEW_PASSWORD, PASSWORD, ProfileTestCase

NOTICE = "Change your password to continue."


class PasswordChangeRequiredTests(ProfileTestCase):
    """An admin set the password of Alice, who is signed in."""

    def setUp(self):
        super().setUp()
        set_must_change_password(self.alice, True)
        # The flag is copied into the session when the user signs in
        self.client.force_login(self.alice)

    def test_session(self):
        """
        The checks read the flag from the session, not from the database: it is copied there on signing in and removed
        when the user changes the password.
        """
        self.assertIs(self.client.session[SESSION_FLAG], True)
        bob = Client()
        bob.force_login(self.bob)
        self.assertNotIn(SESSION_FLAG, bob.session)
        self.assertEqual(bob.get(reverse("web:topology")).status_code, 200)
        # Without the flag in the session the request goes through, see AdminPasswordEndsSessionsTests for why no
        # session can be in that state
        session = self.client.session
        del session[SESSION_FLAG]
        session.save()
        self.assertEqual(self.client.get(reverse("web:topology")).status_code, 200)

    def test_flag(self):
        """Users without a profile need not change the password; clearing the flag of such a user writes nothing."""
        self.assertTrue(must_change_password(self.alice))
        self.assertFalse(must_change_password(self.bob))
        set_must_change_password(self.bob, False)
        self.assertFalse(UserProfile.objects.filter(user=self.bob).exists())

    def test_pages_redirect_to_the_profile(self):
        """The other pages, also those of the admins, lead to the profile page."""
        get_user_model().objects.filter(pk=self.alice.pk).update(is_superuser=True, is_staff=True)
        for url in (reverse("web:topology"), reverse("web:live"), reverse("web:config"), reverse("web:admin-users")):
            with self.subTest(url=url):
                self.assertRedirects(self.client.get(url), self.url, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(reverse("web:topology")), self.url, fetch_redirect_response=False)
        # Pages that do not exist stay so
        self.assertEqual(self.client.get("/no-such-page/").status_code, 404)

    def test_api_is_refused(self):
        """The other endpoints of the API answer 403 with the URL of the profile page, before their view runs."""
        get_user_model().objects.filter(pk=self.alice.pk).update(is_superuser=True, is_staff=True)
        for url in (reverse("realtime:status"), reverse("service:users"), "/api/config/schema/"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.json(), {"error": MUST_CHANGE_PASSWORD, "details": {"password_change_url": self.url}}
                )
        self.assertEqual(self.client.get("/api/no-such-endpoint/").status_code, 404)

    def test_allowed(self):
        """The profile page and its API, the health check and signing out stay open."""
        response = self.client.get(self.url)
        self.assertContains(response, NOTICE)
        self.assertEqual(self.client.get(reverse("health_check")).status_code, 200)
        response = self.client.patch(
            reverse("profile-api"), json.dumps({"first_name": "Alicia"}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse("profile-confirmation"))
        self.assertEqual(response.json(), {"error": "Your email address needs no confirmation."})
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"), fetch_redirect_response=False)
        # Signed out: the pages ask to sign in, as usual
        response = self.client.get(reverse("web:topology"))
        self.assertRedirects(response, f"{reverse('login')}?next=/", fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("service:users")).status_code, 401)

    def test_page(self):
        """The notice above the form; the password section is required and its first field has the focus."""
        response = self.client.get(self.url)
        self.assertContains(
            response,
            '<div class="alert alert--warning profile-password-required" id="password-change-required" role="alert">'
            f"<span><strong>{NOTICE}</strong> An admin has set your password. Enter it as the old password below, "
            "then choose a new one.</span></div>",
            html=True,
        )
        self.assertContains(response, '<span class="admin-section__sub" id="profile-password-sub">required</span>')
        self.assertContains(response, 'name="old_password" autocomplete="current-password" autofocus>')
        # The header shows no states of the services, and they are not even read; the page still gets its socket
        for name, label in (("mqtt", "MQTT"), ("configdb", "MongoDB"), ("datadb", "PostgreSQL")):
            self.assertContains(response, f'<span class="status-dot" data-status="{name}" hidden>{label}</span>')
        self.assertContains(
            response, f'<div class="site-header__status" data-socket-url="/ws/live/" data-user="{self.alice.pk}">'
        )
        with mock.patch("realtime.context_processors.get_listener_status") as listener:
            self.client.get(self.url)
        listener.assert_not_called()
        # Saving the name only keeps the notice
        self.save(first_name="Alicia")
        self.assertContains(self.client.get(self.url), NOTICE)
        self.assertTrue(must_change_password(self.alice))

    def test_change_password(self):
        """The user chose a new password on the profile page: the other pages open again."""
        get_user_model().objects.filter(pk=self.alice.pk).update(is_superuser=True, is_staff=True)
        response = self.change_password()
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertFalse(UserProfile.objects.get(user=self.alice).must_change_password)
        self.assertNotIn(SESSION_FLAG, self.client.session)
        response = self.client.get(self.url)
        self.assertNotContains(response, NOTICE)
        self.assertContains(response, 'data-status="mqtt"')
        self.assertContains(response, '<span class="admin-section__sub" id="profile-password-sub">leave empty')
        self.assertEqual(self.client.get(reverse("web:topology")).status_code, 200)
        self.assertEqual(self.client.get(reverse("service:users")).status_code, 200)

    def test_change_password_with_the_api(self):
        """The script of the page saves the new password; the API answers like for every user."""
        body = {"old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
        body["password_nonce"] = password_nonce(self.alice)
        response = self.client.patch(reverse("profile-api"), json.dumps(body), content_type="application/json")
        self.assertTrue(response.json()["password_changed"])
        self.assertFalse(must_change_password(get_user_model().objects.get(pk=self.alice.pk)))
        self.assertEqual(self.client.get(reverse("web:live")).status_code, 200)

    def test_same_password(self):
        """The new password must be another one, also for users who need not change theirs."""
        response = self.change_password(new_password1=PASSWORD, new_password2=PASSWORD)
        self.assertContains(response, forms.SAME_PASSWORD)
        self.assertTrue(must_change_password(self.alice))
        set_must_change_password(self.alice, False)
        response = self.change_password(new_password1=PASSWORD, new_password2=PASSWORD)
        self.assertContains(response, forms.SAME_PASSWORD)


class AdminPasswordEndsSessionsTests(ProfileTestCase):
    """
    A new password an admin hands out ends ALL sessions of the user. KEEP THIS TEST.

    This is required for security alone: an admin sets a new password when an account may be compromised, and whoever
    took it over must lose access at once, not when the session expires. The password flag also relies on it: the checks
    read it from the session (service.password_change.SESSION_FLAG), so a session from before the new password must not
    go on without it.
    """

    def test_sessions_end(self):
        """Alice's session ends when an admin sets her password; signed in again, she must change it."""
        admin = Client()
        admin.force_login(get_user_model().objects.create_superuser("root", password=PASSWORD))
        self.assertEqual(self.client.get(reverse("web:topology")).status_code, 200)
        other_browser = Client()
        other_browser.force_login(self.alice)
        response = admin.patch(
            reverse("service:user", args=[self.alice.pk]),
            json.dumps({"password": NEW_PASSWORD}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        # Every session of Alice is signed out: the pages ask to sign in, the API answers 401
        for client in (self.client, other_browser):
            response = client.get(reverse("web:topology"))
            self.assertRedirects(response, f"{reverse('login')}?next=/", fetch_redirect_response=False)
            self.assertEqual(client.get(reverse("service:users")).status_code, 401)
        # Signed in with the new password, she must change it
        self.assertTrue(self.client.login(username="alice", password=NEW_PASSWORD))
        self.assertIs(self.client.session[SESSION_FLAG], True)
        self.assertRedirects(self.client.get(reverse("web:topology")), self.url, fetch_redirect_response=False)

    def test_sessions_of_an_earlier_key_end(self):
        """The sessions that an earlier secret key (DJANGO_SECRET_KEY_FALLBACKS) keeps valid end as well."""
        admin = Client()
        admin.force_login(get_user_model().objects.create_superuser("root", password=PASSWORD))
        with override_settings(SECRET_KEY="earlier-key"):
            used, unused = Client(), Client()
            used.force_login(self.alice)
            unused.force_login(self.alice)
        with override_settings(SECRET_KEY_FALLBACKS=["earlier-key"]):
            # Used after the change of the key, a session is signed with the new key from then on
            self.assertEqual(used.get(reverse("web:topology")).status_code, 200)
            response = admin.patch(
                reverse("service:user", args=[self.alice.pk]),
                json.dumps({"password": NEW_PASSWORD}),
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200)
            for client in (used, unused):
                response = client.get(reverse("web:topology"))
                self.assertRedirects(response, f"{reverse('login')}?next=/", fetch_redirect_response=False)
