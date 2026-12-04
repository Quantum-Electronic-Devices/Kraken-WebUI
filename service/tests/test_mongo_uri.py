"""Tests of the credentials in MongoDB connection strings."""

from django.test import SimpleTestCase

from service import mongo_uri


class CredentialsTests(SimpleTestCase):
    """The credentials as pymongo reads them."""

    def test_credentials(self):
        """User and password are decoded; the user information ends before the first slash."""
        cases = {
            "mongodb://kraken:s%40cret%2F%3A@db:27017/sensors?authSource=admin": ("kraken", "s@cret/:"),
            "mongodb+srv://a%20b:p+w@cluster.example.com/": ("a b", "p w"),
            "mongodb://user@db1,db2:27018": ("user", None),
            "mongodb://user:@db": ("user", ""),
            "mongodb://db:27017": None,
            "mongodb://db:27017/?appName=a@b": None,
            "mongodb://db?x=a@b": None,
            "http://user:pw@db": None,
            "": None,
            None: None,
        }
        for uri, expected in cases.items():
            self.assertEqual(mongo_uri.credentials(uri), expected, uri)


class MaskTests(SimpleTestCase):
    """The password is replaced by exactly eight stars, also if it is not escaped properly."""

    def test_mask(self):
        """Only the password is masked."""
        cases = {
            "mongodb://kraken:s%40cret@db:27017/sensors?authSource=admin": (
                "mongodb://kraken:********@db:27017/sensors?authSource=admin"
            ),
            "mongodb+srv://a:b@c,d/e": "mongodb+srv://a:********@c,d/e",
            # Unescaped special characters in the password, which pymongo rejects, are hidden, too.
            "mongodb://u:pa/ss@db/sensors": "mongodb://u:********@db/sensors",
            "mongodb://u:p@ss@db": "mongodb://u:********@db",
            "mongodb://u:p?w@db": "mongodb://u:********@db",
            # Without a password, nothing is hidden.
            "mongodb://user@db:27017": "mongodb://user@db:27017",
            "mongodb://user:@db": "mongodb://user:@db",
            "mongodb://db:27017/?appName=a@b": "mongodb://db:27017/?appName=a@b",
            "mongodb://db:27017": "mongodb://db:27017",
            "other://u:pw@db": "other://u:pw@db",
        }
        for uri, expected in cases.items():
            self.assertEqual(mongo_uri.mask(uri), expected, uri)
        self.assertIsNone(mongo_uri.mask(None))

    def test_is_masked(self):
        """A URI is masked if its password is the mask."""
        self.assertTrue(mongo_uri.is_masked("mongodb://u:********@db"))
        self.assertFalse(mongo_uri.is_masked("mongodb://u:%2A%2A%2A%2A%2A%2A%2A%2A@db"))
        self.assertFalse(mongo_uri.is_masked("mongodb://u:pw@db"))
        self.assertFalse(mongo_uri.is_masked("mongodb://db"))


class UnmaskTests(SimpleTestCase):
    """The round trip of the settings page."""

    CURRENT = "mongodb://kraken:s%40cret@old:27017/sensors"

    def test_kept_for_the_same_user(self):
        """The masked password is replaced with the current one if the user is unchanged; the rest may change."""
        masked = mongo_uri.mask(self.CURRENT)
        self.assertEqual(mongo_uri.unmask(masked, self.CURRENT), self.CURRENT)
        self.assertEqual(
            mongo_uri.unmask("mongodb+srv://kraken:********@new/other?tls=true", self.CURRENT),
            "mongodb+srv://kraken:s%40cret@new/other?tls=true",
        )

    def test_new_password(self):
        """A password other than the mask replaces the current one; URIs without a password are unchanged."""
        for uri in ("mongodb://kraken:new@old", "mongodb://kraken@old", "mongodb://old", "mongodb://kraken:*@old"):
            self.assertEqual(mongo_uri.unmask(uri, self.CURRENT), uri)

    def test_rejected(self):
        """The mask is rejected for another user and if there is no current password."""
        for current in (self.CURRENT, "mongodb://other:pw@old", "mongodb://kraken@old", "mongodb://kraken:@old", None):
            uri = "mongodb://admin:********@old" if current == self.CURRENT else "mongodb://kraken:********@old"
            with self.assertRaisesRegex(ValueError, "only kept for the same user"):
                mongo_uri.unmask(uri, current)


class EscapedTests(SimpleTestCase):
    """Special characters in the user information must be percent-encoded."""

    def test_valid(self):
        """Encoded characters, URIs without credentials and the mask are accepted."""
        for uri in (
            "mongodb://k%40raken:p%40ss%3A%2F%25@db/x",
            "mongodb://user@db",
            "mongodb://db:27017/?appName=x",
            "mongodb://u:********@db",
        ):
            mongo_uri.check_escaped(uri)

    def test_invalid(self):
        """Unescaped characters are rejected with a hint."""
        for uri in (
            "mongodb://u:p@ss@db",
            "mongodb://u:pa/ss@db/x",
            "mongodb://u:p:w@db",
            "mongodb://u:100%@db",
            "mongodb://u[1]@db",
        ):
            with self.assertRaisesRegex(ValueError, "percent-encoded, e.g. @ as %40", msg=uri):
                mongo_uri.check_escaped(uri)


class RedactTests(SimpleTestCase):
    """Passwords are hidden in free text."""

    def test_redact(self):
        """URIs in the text are masked and the given passwords are hidden, raw and decoded."""
        text = "Failed: mongodb://u:s%40cret@db:1/x, 'mongodb://v:other@db2'. Password s@cret or s%40cret, plain pw1"
        self.assertEqual(
            mongo_uri.redact(text, "mongodb://u:s%40cret@db:1/x", "pw1", None, "", "mongodb://nopw@db"),
            "Failed: mongodb://u:********@db:1/x, 'mongodb://v:********@db2'. Password ******** or ********, "
            "plain ********",
        )
        self.assertEqual(mongo_uri.redact("nothing secret", "mongodb://u:@db"), "nothing secret")
