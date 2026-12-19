"""Tests of the sorting helpers."""

from django.test import SimpleTestCase

from core.sorting import natural_key


class NaturalKeyTests(SimpleTestCase):
    """The natural sort key."""

    def test_natural_key(self):
        """The key alternates text and number runs and always starts with a text run."""
        self.assertEqual(natural_key("West PID 10"), ("west pid ", 10, ""))
        self.assertEqual(natural_key("10 kV"), ("", 10, " kv"))
        self.assertEqual(natural_key(""), ("",))
        self.assertEqual(natural_key("Straße"), ("strasse",))
