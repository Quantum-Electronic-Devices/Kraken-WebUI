"""Tests of the earlier secret keys (DJANGO_SECRET_KEY_FALLBACKS): what they signed stays valid after a change."""

import importlib
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from config import settings as settings_module
from service.tests.helpers import isolate_settings

EARLIER_KEY = "earlier-key"


class SecretKeyFallbacksTests(TestCase):
    """Alice signed in and asked for a link to reset her password before the secret key was changed."""

    def setUp(self):
        isolate_settings(self)
        self.alice = get_user_model().objects.create_user("alice", password="Alice-pass-4711!")
        with override_settings(SECRET_KEY=EARLIER_KEY):
            self.client.force_login(self.alice)
            self.token = default_token_generator.make_token(self.alice)

    @override_settings(SECRET_KEY_FALLBACKS=[EARLIER_KEY])
    def test_earlier_key(self):
        """With the earlier key among the fallbacks, the session and the link stay valid."""
        self.assertEqual(self.client.get(reverse("web:topology")).status_code, 200)
        self.assertTrue(default_token_generator.check_token(self.alice, self.token))

    @override_settings(SECRET_KEY_FALLBACKS=["another-key"])
    def test_removed_key(self):
        """Once the earlier key is removed, the session and the link are no longer valid."""
        response = self.client.get(reverse("web:topology"))
        self.assertRedirects(response, f"{reverse('login')}?next=/", fetch_redirect_response=False)
        self.assertFalse(default_token_generator.check_token(self.alice, self.token))

    def test_removed_key_after_use(self):
        """A session used while the earlier key was a fallback goes on after the key is removed."""
        with override_settings(SECRET_KEY_FALLBACKS=[EARLIER_KEY]):
            self.client.get(reverse("web:topology"))
        self.assertEqual(self.client.get(reverse("web:topology")).status_code, 200)


class StartupTests(SimpleTestCase):
    """The settings of Django as the server reads them at its start (config.settings)."""

    def test_fallbacks(self):
        """Django verifies with the keys of DJANGO_SECRET_KEY_FALLBACKS."""
        try:
            with mock.patch.dict(os.environ, {"DJANGO_SECRET_KEY_FALLBACKS": "earlier-1, earlier-2"}):
                importlib.reload(settings_module)
                self.assertEqual(settings_module.SECRET_KEY_FALLBACKS, ["earlier-1", "earlier-2"])
        finally:
            importlib.reload(settings_module)
