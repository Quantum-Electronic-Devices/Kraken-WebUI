"""Tests of the credentials in MongoDB connection strings."""

from unittest import mock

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


class SecretOptionsTests(SimpleTestCase):
    """The secrets in the query string are masked, kept and redacted like the password."""

    TOKEN = "authMechanism=MONGODB-AWS&authMechanismProperties=AWS_SESSION_TOKEN:"
    CURRENT = f"mongodb://key:s%40cret@db/?{TOKEN}t0ken%2Fx&tlsCertificateKeyFilePassword=k3y"
    MASKED = f"mongodb://key:********@db/?{TOKEN}********&tlsCertificateKeyFilePassword=********"

    def test_mask(self):
        """The session token and the password of the key file are masked, other options and items are kept."""
        cases = {
            self.CURRENT: self.MASKED,
            # Without a password in the user information, among other items, in any letter case
            "mongodb://db/x?authMechanismProperties=ENVIRONMENT:a,aws_session_token:t0ken,SERVICE_NAME:b&tls=1": (
                "mongodb://db/x?authMechanismProperties=ENVIRONMENT:a,aws_session_token:********,SERVICE_NAME:b&tls=1"
            ),
            "mongodb+srv://db/?TLSCERTIFICATEKEYFILEPASSWORD=k3y;appName=a": (
                "mongodb+srv://db/?TLSCERTIFICATEKEYFILEPASSWORD=********;appName=a"
            ),
            # Empty secrets, names that only end like a secret option, and a "?" in the password
            "mongodb://db/?tlsCertificateKeyFilePassword=&authMechanismProperties=AWS_SESSION_TOKEN:": (
                "mongodb://db/?tlsCertificateKeyFilePassword=&authMechanismProperties=AWS_SESSION_TOKEN:"
            ),
            "mongodb://db/?xtlsCertificateKeyFilePassword=a&appName=XAWS_SESSION_TOKEN:b": (
                "mongodb://db/?xtlsCertificateKeyFilePassword=a&appName=XAWS_SESSION_TOKEN:b"
            ),
            "mongodb://u:p?tlsCertificateKeyFilePassword=w@db": "mongodb://u:********@db",
        }
        for uri, expected in cases.items():
            self.assertEqual(mongo_uri.mask(uri), expected, uri)

    def test_round_trip(self):
        """The masked secrets are kept if nothing else changed, and only then."""
        self.assertEqual(mongo_uri.unmask(self.MASKED, self.CURRENT), self.CURRENT)
        token_only = f"mongodb://db/?{self.TOKEN}"
        self.assertTrue(mongo_uri.is_masked(token_only + "********"))
        self.assertEqual(mongo_uri.unmask(token_only + "********", token_only + "t0ken"), token_only + "t0ken")
        self.assertEqual(mongo_uri.unmask(token_only + "new", token_only + "t0ken"), token_only + "new")
        for uri, current in (
            (self.MASKED.replace("@db", "@attacker.example.com"), self.CURRENT),
            (self.MASKED.replace(":********@", ":new@"), self.CURRENT),  # Every masked secret must be typed again
            (token_only + "********", "mongodb://db/"),
            (token_only + "********", None),
        ):
            with self.subTest(uri=uri), self.assertRaisesRegex(ValueError, "only kept if nothing else"):
                mongo_uri.unmask(uri, current)

    def test_redact(self):
        """The secrets of the query string of a URI in a text are masked up to its end."""
        self.assertEqual(
            mongo_uri.redact(f"Failed: '{self.CURRENT}', <mongodb://db/?{self.TOKEN}t0ken> AWS_SESSION_TOKEN:other"),
            f"Failed: '{self.MASKED}', <mongodb://db/?{self.TOKEN}********> AWS_SESSION_TOKEN:other",
        )


class UnmaskTests(SimpleTestCase):
    """The round trip of the settings page."""

    CURRENT = "mongodb://kraken:s%40cret@old:27017/sensors"

    def test_kept_if_unchanged(self):
        """The masked password is replaced with the current one if the rest of the URI is unchanged."""
        masked = mongo_uri.mask(self.CURRENT)
        assert masked is not None
        self.assertEqual(mongo_uri.unmask(masked, self.CURRENT), self.CURRENT)

    def test_new_password(self):
        """A password other than the mask replaces the current one; URIs without a password are unchanged."""
        for uri in ("mongodb://kraken:new@old", "mongodb://kraken@old", "mongodb://old", "mongodb://kraken:*@old"):
            self.assertEqual(mongo_uri.unmask(uri, self.CURRENT), uri)

    def test_rejected_if_anything_else_changed(self):
        """
        The mask is rejected if the user, the hosts, the port, the database or the options changed, so that the stored
        password is never sent to another server.
        """
        for uri in (
            "mongodb://admin:********@old:27017/sensors",
            "mongodb://kraken:********@attacker.example.com:27017/sensors",
            "mongodb://kraken:********@old:27018/sensors",
            "mongodb://kraken:********@old:27017,attacker.example.com/sensors",
            "mongodb+srv://kraken:********@old/sensors",
            "mongodb://kraken:********@old:27017/other",
            "mongodb://kraken:********@old:27017/sensors?authSource=admin",
        ):
            with self.subTest(uri=uri), self.assertRaisesRegex(ValueError, "only kept if nothing else"):
                mongo_uri.unmask(uri, self.CURRENT)

    def test_rejected_without_current_password(self):
        """The mask is rejected if there is no current password."""
        for current in ("mongodb://kraken@old", "mongodb://kraken:@old", "mongodb://old", None):
            with self.subTest(current=current), self.assertRaisesRegex(ValueError, "only kept if nothing else"):
                mongo_uri.unmask("mongodb://kraken:********@old", current)


class EncodeTests(SimpleTestCase):
    """Special characters in the user information are percent-encoded automatically."""

    def test_encoded(self):
        """Unescaped characters of the user name and password are encoded so that pymongo reads them as typed."""
        for uri, expected in (
            ("mongodb://u:p@ss@db", "mongodb://u:p%40ss@db"),
            ("mongodb://u:pa/ss@db/x", "mongodb://u:pa%2Fss@db/x"),
            ("mongodb://u:p:w@db", "mongodb://u:p%3Aw@db"),
            ("mongodb://u:100%@db", "mongodb://u:100%25@db"),
            ("mongodb://u[1]@db", "mongodb://u%5B1%5D@db"),
            ("mongodb://u:a+b c@db", "mongodb://u:a%2Bb%20c@db"),
            ("mongodb://u:p?w#x@db/?tls=true", "mongodb://u:p%3Fw%23x@db/?tls=true"),
            ("mongodb+srv://k@raken:pä@db", "mongodb+srv://k%40raken:pä@db"),
        ):
            with self.subTest(uri=uri):
                self.assertEqual(mongo_uri.encode_credentials(uri), expected)
                self.assertEqual(mongo_uri.encode_credentials(expected), expected)  # Encoding twice changes nothing
        self.assertEqual(mongo_uri.credentials("mongodb://u:a%2Bb%20c@db"), ("u", "a+b c"))

    def test_unchanged(self):
        """Encoded credentials, URIs without credentials, the mask and other strings are returned unchanged."""
        for uri in (
            "mongodb://k%40raken:p%40ss%3A%2F%25@db/x",
            "mongodb://user@db",
            "mongodb://db:27017/?appName=x",
            "mongodb://u:********@db",
            "not a uri",
        ):
            with self.subTest(uri=uri):
                self.assertEqual(mongo_uri.encode_credentials(uri), uri)


class RedactTests(SimpleTestCase):
    """Passwords are hidden in free text."""

    def test_redact(self):
        """The password of every URI in the text is masked."""
        text = "Failed: mongodb://u:s%40cret@db:1/x, 'mongodb+srv://v:other@db2'. mongodb://nopw@db mongodb://u:@db"
        self.assertEqual(
            mongo_uri.redact(text),
            "Failed: mongodb://u:********@db:1/x, 'mongodb+srv://v:********@db2'. mongodb://nopw@db mongodb://u:@db",
        )
        self.assertEqual(mongo_uri.redact("nothing secret"), "nothing secret")

    def test_redact_quoted_password(self):
        """A password with a quote or an angle bracket, which end a URI in a text, is masked as well."""
        for password in ('pa"ss', "pa'ss", "pa<ss", "pa>ss", "\"'<>"):
            with self.subTest(password=password):
                text = f"Failed: 'mongodb://u:{password}@db:1/x', \"mongodb://db2\" <mongodb://v:other@db3>"
                self.assertEqual(
                    mongo_uri.redact(text),
                    "Failed: 'mongodb://u:********@db:1/x', \"mongodb://db2\" <mongodb://v:********@db3>",
                )

    def test_encoded_credentials_end_no_uri(self):
        """Whitespace, quotes and angle brackets in the credentials are encoded: a client echoes no URI they cut."""
        encoded = mongo_uri.encode_credentials("mongodb://u<1>:pa\"s's\tw\u00a0x\ny@db")
        self.assertEqual(encoded, "mongodb://u%3C1%3E:pa%22s%27s%09w%C2%A0x%0Ay@db")
        self.assertEqual(mongo_uri.redact(f"Failed: {encoded}"), "Failed: mongodb://u%3C1%3E:********@db")

    def test_redact_is_no_oracle(self):
        """A password outside a URI is left alone, so text chosen by an attacker cannot confirm a guessed password."""
        self.assertEqual(
            mongo_uri.redact("Unknown database 's@cret' at mongodb://u:s%40cret@db"),
            "Unknown database 's@cret' at mongodb://u:********@db",
        )


class CheckTests(SimpleTestCase):
    """The connection string is checked with the parser of pymongo, without looking up DNS records."""

    def test_valid(self):
        """Hosts, ports, credentials, a database, options and a socket are accepted."""
        for uri in (
            "mongodb://db",
            "mongodb://kraken:s%40cret@db1,db2:27018/sensors?replicaSet=rs0&authSource=admin",
            "mongodb://[::1]:27017",
            "mongodb://%2Ftmp%2Fmongodb-27017.sock",
            "mongodb+srv://cluster.example.com",
            "mongodb+srv://kraken:s3cret@cluster.example.com/sensors?tls=true",
        ):
            mongo_uri.check(uri)

    def test_invalid(self):
        """The first sentence of the reason of pymongo is given, never the URI or its password."""
        invalid = {
            "mongodb://db:99999": "Port must be an integer between 0 and 65535.",
            "mongodb://db:0": "Port must be an integer between 0 and 65535.",
            "mongodb://kraken:s3cret@db:abc": "Port contains non-digit characters.",
            "mongodb://db/?replicaSet": "MongoDB URI options are key=value pairs.",
            "mongodb://kraken:s3cret@db/?foo=1": "Unknown option.",
            "mongodb://db/?tls=maybe": "The value of tls must be 'true' or 'false'.",
            "mongodb://": "Must provide at least one hostname or IP.",
            "mongodb+srv://cluster.example.com/?replicaSet": "MongoDB URI options are key=value pairs.",
        }
        for uri, reason in invalid.items():
            with self.assertRaises(ValueError, msg=uri) as context:
                mongo_uri.check(uri)
            self.assertEqual(str(context.exception), f"Not a valid MongoDB connection string: {reason}")

    def test_srv_is_not_resolved(self):
        """A mongodb+srv:// URI with a host that does not exist passes: only its options can be checked offline."""
        with mock.patch("pymongo.uri_parser.parse_uri", side_effect=AssertionError("DNS lookup")):
            mongo_uri.check("mongodb+srv://does-not-exist.invalid/?replicaSet=rs0")
