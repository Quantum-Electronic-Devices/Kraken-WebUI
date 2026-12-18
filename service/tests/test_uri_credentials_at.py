"""
A ``@`` in the user name or password of the three hosts with credentials: the configuration database (MongoDB), the
sensor data database (PostgreSQL) and the SMTP server.

Every case is written as is and percent-encoded (``%40``), in the environment and on the settings page. The stored or
effective host is the encoded one, the client gets the decoded credentials and the right host, the password is masked
and saving the masked host keeps it.
"""

import logging
import os
from typing import TYPE_CHECKING
from unittest import mock
from urllib.parse import quote

from django.test import TestCase, override_settings
from django.urls import reverse
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pymongo import uri_parser

from service import effective, mail, mongo_uri, postgres
from service.models import ServiceSettings
from service.tests.base import ApiTestCase
from service.tests.helpers import DEFAULT_CONFIG_DATABASE, DEFAULT_DATA_DATABASE, DEFAULT_EMAIL, isolate_settings
from service.uri_credentials import MASK
from service.validation import InvalidValuesError, clean_values

# User name and password (None: none), decoded. Each password is in no user name, mask or host.
CREDENTIALS = (
    ("mail@example.com", None),  # A user name that is an email address, without a password
    ("mail@example.com", "Pa55w0rd"),
    ("kraken", "p@ss"),
    ("kraken", "@s@cret/w:r+d 1%z@"),  # With the other special characters
    ("mail@example.com", "s@cret"),  # Both
    ("a@b@c.example", "@pw@"),  # Several @ in both
)


def encode(part):
    """Percent-encode a user name or password: the encoding of service.uri_credentials for these characters."""
    return quote(part, safe="")


def userinfos(user, password):
    """The user information written as is and percent-encoded, and the encoded one that is stored."""
    encoded = encode(user) + ("" if password is None else ":" + encode(password))
    raw = user + ("" if password is None else ":" + password)
    return {"raw": raw, "encoded": encoded}, encoded


def cases(templates):
    """
    Every template with every credentials, written as is and encoded.

    Yields
    ------
    tuple
        The host as written, the stored (encoded) host, the masked host, the user, the password, the template and its
        expected client options.
    """
    for template, expected in templates:
        for user, password in CREDENTIALS:
            written, stored_info = userinfos(user, password)
            stored = template.format(stored_info)
            masked = stored if password is None else template.format(f"{encode(user)}:{MASK}")
            for form, userinfo in written.items():
                yield form, template.format(userinfo), stored, masked, user, password, expected


if TYPE_CHECKING:
    MixinBase = TestCase
else:
    MixinBase = object


class AtInCredentialsMixin(MixinBase):
    """The checks shared by the three hosts. The subclasses set the attributes and :meth:`check_client`."""

    FIELD = ""
    ENV = ""
    USERNAME_FIELD = ""
    TEMPLATES: tuple[tuple[str, dict], ...] = ()

    def setUp(self):  # pylint: disable=invalid-name  # Of TestCase
        """Isolate the settings."""
        isolate_settings(self)

    def store(self, **values):
        """Store values on the settings page."""
        instance = ServiceSettings.load()
        for name, item in values.items():
            setattr(instance, name, item)
        instance.save()

    def effective_host(self):
        """The effective host."""
        return effective.value(self.FIELD)

    def check_client(self, host, user, password, expected):
        """Check what the client gets: the decoded credentials and the host."""
        raise NotImplementedError

    def assert_hidden(self, text, password):
        """The password is in the text neither as is nor encoded."""
        if password is not None:
            self.assertNotIn(password, text)
            self.assertNotIn(encode(password), text)

    def check_effective(self, stored, masked, user, password, expected):
        """The effective host, the client options and the masked host on the settings page."""
        self.assertEqual(self.effective_host(), stored)
        self.check_client(stored, user, password, expected)
        fields = {field["name"]: field for field in effective.describe()}
        self.assertEqual(fields[self.FIELD]["value"], masked)
        self.assertEqual(fields[self.USERNAME_FIELD]["overridden_by"], self.FIELD)
        self.assert_hidden(str(fields), password)

    def test_environment(self):
        """From the environment variable: encoded, decoded for the client, masked, not in the warning."""
        for form, host, stored, masked, user, password, expected in cases(self.TEMPLATES):
            with self.subTest(form=form, host=host), mock.patch.dict(os.environ, {self.ENV: host}):
                self.assertEqual(effective.environment_errors(), {})
                self.check_effective(stored, masked, user, password, expected)
                self.store(**{self.USERNAME_FIELD: "ui-user"})
                with self.assertLogs("service.effective", "WARNING") as logs:
                    effective.warn_ignored_credentials()
                self.assertIn(f"({masked})", logs.output[0])
                self.assert_hidden("\n".join(logs.output), password)
                self.store(**{self.USERNAME_FIELD: None})

    def test_settings_page(self):
        """Saved on the settings page: stored encoded, decoded for the client, masked."""
        for form, host, stored, masked, user, password, expected in cases(self.TEMPLATES):
            with self.subTest(form=form, host=host):
                self.assertEqual(clean_values({self.FIELD: host}), {self.FIELD: stored})
                self.store(**{self.FIELD: stored})
                self.check_effective(stored, masked, user, password, expected)

    def test_round_trip(self):
        """The masked host sent back keeps the stored password, also with the user name written as is."""
        for index, (template, _) in enumerate(self.TEMPLATES):
            other = self.TEMPLATES[(index + 1) % len(self.TEMPLATES)][0]
            for user, password in CREDENTIALS:
                if password is None:
                    continue
                stored = userinfos(user, password)[1]
                with self.subTest(template=template, user=user, password=password):
                    self.store(**{self.FIELD: template.format(stored)})
                    for masked_user in (encode(user), user):
                        masked = template.format(f"{masked_user}:{MASK}")
                        self.assertEqual(clean_values({self.FIELD: masked}), {self.FIELD: template.format(stored)})
                    # Another host must not get the stored password
                    with self.assertRaises(InvalidValuesError) as context:
                        clean_values({self.FIELD: other.format(f"{encode(user)}:{MASK}")})
                    self.assertIn("Enter the password", context.exception.errors[self.FIELD][0])
                    self.assert_hidden(str(context.exception.errors), password)


@override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE)
class MongoAtTests(AtInCredentialsMixin, TestCase):
    """The connection string of the configuration database."""

    FIELD = "config_db_host"
    ENV = "CONFIG_DATABASE_HOST"
    USERNAME_FIELD = "config_db_username"
    TEMPLATES = (
        (
            "mongodb://{}@db.example.com:27017/sensors?authSource=admin",
            {"nodelist": [("db.example.com", 27017)], "database": "sensors", "options": {"authSource": "admin"}},
        ),
        (
            "mongodb://{}@db1.example.com,db2.example.com:27018/?replicaSet=rs0",
            {"nodelist": [("db1.example.com", 27017), ("db2.example.com", 27018)], "options": {"replicaSet": "rs0"}},
        ),
        ("mongodb://{}@192.0.2.10", {"nodelist": [("192.0.2.10", 27017)], "database": None}),
        ("mongodb+srv://{}@cluster.example.com/sensors", {}),  # parse_uri would look up the SRV record
    )

    def effective_host(self):
        return effective.config_database_settings()["host"]

    def check_client(self, host, user, password, expected):
        # The separate credentials are not passed: pymongo takes them from the URI
        config = effective.config_database_settings()
        self.assertEqual(effective.config_database_credentials(config | {"username": "u", "password": "p"}), {})
        self.assertEqual(mongo_uri.credentials(host), (user, password))
        if expected:
            parsed = uri_parser.parse_uri(host)
            # pymongo gives an empty password for "user@"
            self.assertEqual((parsed["username"], parsed["password"] or None), (user, password))
            for key, item in expected.items():
                self.assertEqual(dict(parsed[key]) if key == "options" else parsed[key], item, key)


@override_settings(KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE, KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE)
class PostgresAtTests(AtInCredentialsMixin, TestCase):
    """The URL of the sensor data database, in every scheme and form of the host."""

    FIELD = "data_db_host"
    ENV = "DATABASE_HOST"
    USERNAME_FIELD = "data_db_username"
    TEMPLATES = (
        (
            "postgres://{}@db.example.com:5433/data?sslmode=require",
            {"host": "db.example.com", "port": 5433, "dbname": "data", "sslmode": "require"},
        ),
        ("postgresql://{}@192.0.2.20", {"host": "192.0.2.20", "port": 5432, "dbname": "sensors"}),
        (
            "psql://{}@db1.example.com:5433,db2.example.com/data?target_session_attrs=read-write",
            {"host": "db1.example.com,db2.example.com", "port": "5433,5432", "target_session_attrs": "read-write"},
        ),
        ("pgsql://{}@[2001:db8::5]:5434/data", {"host": "2001:db8::5", "port": 5434, "dbname": "data"}),
        ("postgis://{}@//var/run/postgresql/data", {"host": "/var/run/postgresql", "dbname": "data"}),
        ("postgres://{}@%2Fvar%2Frun%2Fpostgresql:5433/data", {"host": "/var/run/postgresql", "port": 5433}),
    )

    def effective_host(self):
        return effective.data_database_settings()["host"]

    def check_client(self, host, user, password, expected):
        config = effective.data_database_settings() | {"username": "ui-user", "password": "ui-pw"}
        options = postgres.connection_options(config)
        self.assertEqual(options["user"], user)
        self.assertEqual(options["password"], password or "ui-pw")
        for key, item in expected.items():
            self.assertEqual(options[key], item, key)
        # libpq gets the decoded credentials
        conninfo = conninfo_to_dict(make_conninfo(**options))
        self.assertEqual((conninfo["user"], conninfo["password"]), (user, password or "ui-pw"))
        parts = postgres.url_parts(host)
        self.assertIn("username", parts)
        self.assertEqual("password" in parts, password is not None)


@override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL | {"sender": "kraken@example.com"})
class SmtpAtTests(AtInCredentialsMixin, TestCase):
    """The URL of the SMTP server."""

    FIELD = "email_host"
    ENV = "SMTP_HOST"
    USERNAME_FIELD = "email_username"
    TEMPLATES = (
        ("smtp://{}@mail.example.com", {"host": "mail.example.com", "port": 25, "use_tls": False, "use_ssl": False}),
        ("smtp+tls://{}@mail.example.com:2525", {"host": "mail.example.com", "port": 2525, "use_tls": True}),
        ("smtp+ssl://{}@[2001:db8::25]", {"host": "2001:db8::25", "port": 465, "use_ssl": True}),
        ("smtp+ssl://{}@192.0.2.25:2465", {"host": "192.0.2.25", "port": 2465, "use_ssl": True}),
    )

    def check_client(self, host, user, password, expected):
        self.store(email_password="ui-pw")
        with mock.patch.object(mail, "get_connection") as get_connection:
            mail._message(  # pylint: disable=protected-access
                effective.email_settings(), "admin@example.com", "Subject", "Body"
            )
        options = get_connection.call_args.kwargs
        self.assertEqual((options["username"], options["password"]), (user, password or "ui-pw"))
        for key, item in expected.items():
            self.assertEqual(options[key], item, key)
        self.store(email_password=None)


@override_settings(
    KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE,
    KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE,
    KRAKEN_EMAIL=DEFAULT_EMAIL,
)
class AtInCredentialsApiTests(ApiTestCase):
    """The PATCH API of the settings page with a user name and a password with @, written as is."""

    TEMPLATES = {
        "config_db_host": "mongodb://{}@db.example.com/sensors?authSource=admin",
        "data_db_host": "postgres://{}@db.example.com:5433/data",
        "email_host": "smtp+ssl://{}@mail.example.com",
    }

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        patcher = mock.patch("service.views.apply_settings")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_patch(self):
        """Stored encoded, returned masked; the masked host sent back keeps the password."""
        url = reverse("service:settings")
        for name, template in self.TEMPLATES.items():
            stored = template.format("mail%40example.com:s%40cr%2Fet")
            masked = template.format(f"mail%40example.com:{MASK}")
            for host in (template.format("mail@example.com:s@cr/et"), stored, masked):
                with self.subTest(name=name, host=host), self.assertLogs("service", "INFO") as logs:
                    logging.getLogger("service").info("Saving %s", name)  # Saving the same host again logs nothing
                    response = self.send("patch", url, {name: host})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(getattr(ServiceSettings.objects.get(), name), stored)
                    fields = {field["name"]: field for field in response.json()["fields"]}
                    self.assertEqual(fields[name]["value"], masked)
                    for text in (response.content.decode(), "\n".join(logs.output)):
                        self.assertNotIn("s@cr/et", text)
                        self.assertNotIn("s%40cr%2Fet", text)
