"""Common setup of the API tests of the service app."""

import json

from django.contrib.auth import get_user_model
from django.test import TestCase

from core import ratelimit
from service.models import User
from service.tests.helpers import isolate_settings

PASSWORD = "Correct-Horse-42!"


class ApiTestCase(TestCase):
    """Users of every role, an isolated environment and JSON helpers."""

    # Created in setUpTestData()
    viewer: User
    editor: User
    admin: User

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.viewer = users.create_user("viewer", password=PASSWORD)
        cls.editor = users.create_user("editor", password=PASSWORD, is_staff=True)
        cls.admin = users.create_user("admin", password=PASSWORD, is_staff=True, is_superuser=True)

    def setUp(self):
        isolate_settings(self)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)

    def send(self, method, url, data=None, client=None, **extra):
        """Send a JSON request."""
        client = client or self.client
        body = data if isinstance(data, (str, bytes)) else json.dumps(data if data is not None else {})
        return getattr(client, method)(url, data=body, content_type="application/json", **extra)
