"""Tests of the sorting helpers."""

from django.test import SimpleTestCase

from core.sorting import natural_key, natural_sorted


class NaturalKeyTests(SimpleTestCase):
    """The natural sort key."""

    def test_natural_key(self):
        """The key alternates text and number runs and always starts with a text run."""
        self.assertEqual(natural_key("West PID 10"), ("west pid ", 10, ""))
        self.assertEqual(natural_key("10 kV"), ("", 10, " kv"))
        self.assertEqual(natural_key(""), ("",))
        self.assertEqual(natural_key("Straße"), ("strasse",))


class NaturalSortedTests(SimpleTestCase):
    """Sorting by the natural key with the text as the tie-break."""

    def test_texts(self):
        """Numbers by their value, case-insensitively; texts with the same key by the text itself."""
        texts = ["lab 10", "Lab 2", "lab 2", "Lab 02", "beta", "Alpha"]
        self.assertEqual(natural_sorted(texts), ["Alpha", "beta", "Lab 02", "Lab 2", "lab 2", "lab 10"])
        self.assertEqual(natural_sorted(reversed(texts)), natural_sorted(texts))

    def test_key(self):
        """The items are sorted by the text `key` returns."""
        items = [{"name": "PID 10"}, {"name": "pid 9"}, {"name": "PID 9"}]
        self.assertEqual(
            natural_sorted(items, key=lambda item: item["name"]),
            [{"name": "PID 9"}, {"name": "pid 9"}, {"name": "PID 10"}],
        )
