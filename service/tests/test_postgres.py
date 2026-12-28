"""Tests of the host of the sensor data database: hostname[:port] or a PostgreSQL URL, and the connection options."""

from django.test import SimpleTestCase

from service import postgres
from service.postgres import Target
from service.tests.fake_postgres import FakeServer

TIMEOUTS = "-c statement_timeout=5000 -c lock_timeout=5000"
CONFIG = {"host": None, "username": "setting-user", "password": "setting-pw", "database": "setting_db", "timeout": 5.0}


class ParseTests(SimpleTestCase):
    """The accepted forms of the host."""

    def test_hostname(self):
        """hostname or hostname:port, with the default port 5432."""
        self.assertEqual(postgres.parse_host(" db-timescale "), Target("db-timescale", 5432))
        self.assertEqual(postgres.parse_host("192.0.2.1:5433"), Target("192.0.2.1", 5433))
        longest = ("a" * 63 + ".") * 3 + "a" * 61  # 253 characters, the labels 63
        self.assertEqual(postgres.parse_host(longest), Target(longest, 5432))

    def test_schemes(self):
        """Every scheme for PostgreSQL is accepted, in any letter case."""
        for scheme in ("postgres", "postgresql", "psql", "pgsql", "postgis", "PostgreSQL"):
            self.assertEqual(postgres.parse_host(f"{scheme}://db/sensors"), Target("db", None, dbname="sensors"))

    def test_url(self):
        """All parts of a URL, percent-encoded credentials are decoded; missing parts are None."""
        self.assertEqual(
            postgres.parse_host("postgres://kraken:s%40cret%2F%3A+@db.example.com:5433/data?sslmode=require"),
            Target("db.example.com", 5433, "kraken", "s@cret/:+", "data", {"sslmode": "require"}),
        )
        self.assertEqual(postgres.parse_host("postgres://db"), Target("db", None))
        self.assertEqual(postgres.parse_host("postgres://db/"), Target("db", None))
        self.assertEqual(postgres.parse_host("pgsql://kraken@db/x"), Target("db", None, "kraken", dbname="x"))
        self.assertEqual(postgres.parse_host("pgsql://kraken:@db"), Target("db", None, "kraken"))
        self.assertEqual(postgres.parse_host("pgsql://:pw@db"), Target("db", None, password="pw"))
        self.assertEqual(postgres.parse_host("postgres://[::1]:5433/x"), Target("::1", 5433, dbname="x"))
        # Without a host, libpq connects to its default (a local UNIX domain socket).
        self.assertEqual(postgres.parse_host("psql:///x"), Target(None, None, dbname="x"))

    def test_unescaped_credentials(self):
        """Special characters in the credentials are encoded first, so that they are read as typed."""
        self.assertEqual(
            postgres.parse_host("postgres://kraken:p@ss/w#rd @db/x"), Target("db", None, "kraken", "p@ss/w#rd ", "x")
        )
        self.assertEqual(postgres.parse_host("postgres://kraken:p?w@db"), Target("db", None, "kraken", "p?w"))

    def test_socket(self):
        """The directory of a UNIX domain socket instead of the host, percent-encoded or as a path after //."""
        socket = Target("/var/run/postgresql", None, dbname="sensors")
        self.assertEqual(postgres.parse_host("postgres://%2Fvar%2Frun%2Fpostgresql/sensors"), socket)
        self.assertEqual(postgres.parse_host("postgres://%2fvar%2frun%2fpostgresql/sensors"), socket)
        self.assertEqual(postgres.parse_host("postgres:////var/run/postgresql/sensors"), socket)
        self.assertEqual(
            postgres.parse_host("postgres://kraken:pw@%2Fvar%2Frun%2Fpostgresql:5433/sensors"),
            Target("/var/run/postgresql", 5433, "kraken", "pw", "sensors"),
        )
        self.assertEqual(
            postgres.parse_host("postgres://kraken:pw@//var/run/postgresql/sensors"),
            Target("/var/run/postgresql", None, "kraken", "pw", "sensors"),
        )
        # "postgres://path/dbname" is a host named "path", not a socket directory.
        self.assertEqual(postgres.parse_host("postgres://path/dbname"), Target("path", None, dbname="dbname"))

    def test_several_hosts(self):
        """Several hosts, each with its own optional port, like libpq."""
        self.assertEqual(
            postgres.parse_host("postgres://kraken:pw@db1:5433,db2,db3:5434/x"),
            Target(None, None, "kraken", "pw", "x", hosts=(("db1", 5433), ("db2", None), ("db3", 5434))),
        )
        self.assertEqual(postgres.parse_host("postgres://db1,db2/x").hosts, (("db1", None), ("db2", None)))
        self.assertEqual(postgres.parse_host("postgres://db1:,DB2:/x").hosts, (("db1", None), ("DB2", None)))
        self.assertEqual(
            postgres.parse_host("postgres://[::1]:5433,db2,[fe80::1]/x").hosts,
            (("::1", 5433), ("db2", None), ("fe80::1", None)),
        )
        self.assertEqual(
            postgres.parse_host("postgres://%2Fvar%2Frun%2Fpostgresql,db2:5433/x").hosts,
            (("/var/run/postgresql", None), ("db2", 5433)),
        )
        target = postgres.parse_host("postgresql://db1,db2/x?target_session_attrs=read-write&load_balance_hosts=random")
        self.assertEqual(target.options, {"target_session_attrs": "read-write", "load_balance_hosts": "random"})

    def test_invalid_host_lists(self):
        """Empty hosts, invalid hosts and ports are rejected without quoting the URL."""
        cases = {
            "postgres://u:s%40cret@db1,,db2/x": "must not contain empty hosts",
            "postgres://u:s%40cret@:5433,db2/x": "must not contain empty hosts",
            "postgres://u:s%40cret@db1,/x": "must not contain empty hosts",
            "postgres://u:s%40cret@db1,db2:0/x": "Invalid port in the host list",
            "postgres://u:s%40cret@db1,db2:65536/x": "Invalid port in the host list",
            "postgres://u:s%40cret@db1:x,db2/x": "Invalid port in the host list",
            "postgres://u:s%40cret@db1,db2:\u0663/x": "Invalid port in the host list",
            "postgres://u:s%40cret@db1,bad!host/x": "Invalid hostname in the host list",
            "postgres://u:s%40cret@db1,sensor_db/x": "Invalid hostname in the host list",
            "postgres://u:s%40cret@db1,%2Fa%2Cb/x": "Invalid hostname in the host list",
            "postgres://u:s%40cret@[::1],[zz]/x": "Invalid IPv6 address in the host list",
            "postgres://u:s%40cret@[::1],[::2/x": "Invalid IPv6 address in the host list",
            "postgres://u:s%40cret@[::1],[::2]x/x": "Invalid IPv6 address in the host list",
            "postgres://u:s%40cret@db1,[zz]/x": "Invalid IPv6 address in the host list",
        }
        for host, message in cases.items():
            with self.assertRaisesRegex(ValueError, message) as context:
                postgres.parse_host(host)
            self.assertNotIn("cret", str(context.exception), host)
            self.assertNotIn("db1", str(context.exception), host)

    def test_parameters(self):
        """The query parameters are libpq parameters; empty ones are dropped."""
        self.assertEqual(
            postgres.parse_host(
                "postgres://db/x?sslmode=verify-full&sslrootcert=/ca.pem&options=-c%20a%3Db&sslcert="
            ).options,
            {"sslmode": "verify-full", "sslrootcert": "/ca.pem", "options": "-c a=b"},
        )

    def test_invalid(self):
        """Invalid hosts are rejected with a message naming the accepted forms."""
        for host in (
            "bad host",
            "sensor_db",
            "sensor_db:5432",
            "-db",
            "a..b",
            "999.1.1.1",
            "a" * 64 + ".example.com",  # A label of more than 63 characters
            "db." + "a" * 64 + ".example.com",
            ("a" * 63 + ".") * 3 + "a" * 62,  # 254 characters, one too many
            "pg:0",
            "pg:65536",
            "pg:",
            "postgres:/db/x",
            "postgres://db:0/x",
            "postgres://db:65536/x",
            "postgres://db:port/x",
            "postgres://[::1/x",
            # Digits that are not 0-9
            "postgres://db/x?sslmode=²",
            "postgres://db/x?application_name=1²",
        ):
            with self.assertRaisesRegex(ValueError, "^Must be a hostname or hostname:port, or a URL postgres://"):
                postgres.parse_host(host)
        cases = {
            "mysql://db/x": "Unsupported scheme",
            "postgres://db/x y": "must not contain spaces or #",
            "postgres://db/x#y": "must not contain spaces or #",
            "postgres://bad!host/x": "Invalid hostname",
            "postgres://sensor_db/x": "Invalid hostname",
            "0.0.0.0": "is the unspecified address",
            "postgres://%2Fa%2Cb/x": "A socket directory must not contain a comma",
            "postgres:////a,b/x": "A socket directory must not contain a comma",
            "postgres://db/x?conn_max_age=60&autocommit=true": "Not a connection parameter: autocommit, conn_max_age",
            "postgres://db/x?unknown=1": "Unknown connection parameter in the query string: unknown",
            "postgres://db/x?host=other": "Put the host into the URL",
            "postgres://db/x?port=1": "Put the port into the URL",
            "postgres://db/x?dbname=y": "Put the database name into the path",
            "postgres://db/x?user=y": "Put the user into the URL",
            "postgres://db/x?password=y": "Put the password into the URL",
            "postgres://db/x?sslpassword=y": "sslpassword is not supported",
            "postgres://db/x?connect_timeout=60": "Set the timeout with DATABASE_TIMEOUT",
        }
        for host, message in cases.items():
            with self.assertRaisesRegex(ValueError, message):
                postgres.parse_host(host)

    def test_invalid_hides_password(self):
        """The messages never contain the password."""
        for host in ("postgres://u:s%40cret@db:port/x", "postgres://u:s@cret@db:0/x", "postgres://u:s@cret@[x/y"):
            with self.assertRaises(ValueError) as context:
                postgres.parse_host(host)
            self.assertNotIn("cret", str(context.exception))

    def test_url_parts(self):
        """The parts of a URL that replace the separate settings."""
        self.assertEqual(postgres.url_parts("postgres://u:p@db/x"), {"username", "password", "database"})
        self.assertEqual(postgres.url_parts("postgres://u@db"), {"username"})
        self.assertEqual(postgres.url_parts("postgres://:p@db"), {"password"})
        self.assertEqual(postgres.url_parts("postgres:////run/x"), {"database"})
        self.assertEqual(postgres.url_parts("postgres://u:p@db1,db2:5433/x"), {"username", "password", "database"})
        for host in (None, "", "db:5432", "postgres://db", "postgres://u:p@db:0/x"):
            self.assertEqual(postgres.url_parts(host), set(), host)


class MaskTests(SimpleTestCase):
    """The password of a URL is masked like that of the MongoDB connection string."""

    def test_mask(self):
        """Only the password is masked, in every scheme and form."""
        cases = {
            "postgres://kraken:s%40cret@db:5433/x?sslmode=require": (
                "postgres://kraken:********@db:5433/x?sslmode=require"
            ),
            "PGSQL://kraken:s%40cret@db": "PGSQL://kraken:********@db",
            "postgis://u:pw@//var/run/postgresql/x": "postgis://u:********@//var/run/postgresql/x",
            "postgres://u:pw@db1:5433,[::1],db3/x": "postgres://u:********@db1:5433,[::1],db3/x",
            "psql://u:pw@%2Fvar%2Frun/x": "psql://u:********@%2Fvar%2Frun/x",
            # Unescaped special characters in the password are hidden, too.
            "postgresql://u:pa/ss@db/x": "postgresql://u:********@db/x",
            "postgres://u:p@ss@db/x": "postgres://u:********@db/x",
            "postgres://u:p?w@db": "postgres://u:********@db",
            "postgres://u:p:w@db/x": "postgres://u:********@db/x",
            "postgres://u:pa\"s's <w>@db/x": "postgres://u:********@db/x",
            # Without a password, nothing is hidden.
            "postgres://u@db/x": "postgres://u@db/x",
            "postgres://u:@db/x": "postgres://u:@db/x",
            "postgres://db/x?application_name=a@b": "postgres://db/x?application_name=a@b",
            "postgres://db/x": "postgres://db/x",
            "db:5432": "db:5432",
            "mongodb://u:pw@db": "mongodb://u:pw@db",
        }
        for host, expected in cases.items():
            self.assertEqual(postgres.mask(host), expected, host)
        self.assertIsNone(postgres.mask(None))

    def test_is_masked(self):
        """A URL is masked if its password is the mask, in any scheme."""
        self.assertTrue(postgres.is_masked("postgres://kraken:********@db/x"))
        self.assertTrue(postgres.is_masked("PSQL://kraken:********@db1,db2/x?sslmode=require"))
        self.assertFalse(postgres.is_masked("postgres://kraken:%2A%2A%2A%2A%2A%2A%2A%2A@db/x"))
        self.assertFalse(postgres.is_masked("postgres://kraken:pw@db/x"))
        self.assertFalse(postgres.is_masked("postgres://db/x?application_name=********"))
        self.assertFalse(postgres.is_masked("db:5432"))

    def test_encode(self):
        """Special characters in the credentials are percent-encoded, once."""
        for url, encoded in (
            ("postgres://kraken:p@ss/w+rd@db/x", "postgres://kraken:p%40ss%2Fw%2Brd@db/x"),
            ("postgres://k@raken:100%@db", "postgres://k%40raken:100%25@db"),
            ("postgres://u:p?w#x@db/x?sslmode=require", "postgres://u:p%3Fw%23x@db/x?sslmode=require"),
            ("postgres://u<1>:pa\"s's\tw\u00a0x\ny@db", "postgres://u%3C1%3E:pa%22s%27s%09w%C2%A0x%0Ay@db"),
        ):
            with self.subTest(url=url):
                self.assertEqual(postgres.encode_credentials(url), encoded)
                self.assertEqual(postgres.encode_credentials(encoded), encoded)
        for unchanged in (
            "db:5432",
            "postgres://u@db/x",
            "postgres://db/x?application_name=a",
            "postgres://u:********@db",
        ):
            self.assertEqual(postgres.encode_credentials(unchanged), unchanged)

    def test_unmask(self):
        """The masked password is only kept if nothing else in the URL changes."""
        current = "postgres://kraken:s%40cret@db:5433/x"
        self.assertEqual(postgres.unmask("postgres://kraken:********@db:5433/x", current), current)
        for new in ("postgres://kraken:new@db2/x", "postgres://kraken@db:5433/x", "postgres://db2/x", "db2:5432"):
            self.assertEqual(postgres.unmask(new, current), new)
        for changed in (
            "postgres://admin:********@db:5433/x",
            "postgres://kraken:********@attacker.example.com:5433/x",
            "postgres://kraken:********@db:5434/x",
            "postgres://kraken:********@db:5433,attacker.example.com/x",
            "postgresql://kraken:********@db:5433/x",
            "postgres://kraken:********@db:5433/other",
            "postgres://kraken:********@db:5433/x?sslmode=disable",
        ):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "Enter the password in the URI"):
                postgres.unmask(changed, current)

    def test_unmask_without_current_password(self):
        """The mask is rejected if there is no current password."""
        for current in ("postgres://kraken@db/x", "postgres://kraken:@db/x", "postgres://db/x", "db:5432", None):
            with self.subTest(current=current), self.assertRaisesRegex(ValueError, "only kept if nothing else"):
                postgres.unmask("postgres://kraken:********@db/x", current)


class RedactTests(SimpleTestCase):
    """Passwords are hidden in free text, e.g. an error message of libpq."""

    def test_redact(self):
        """The password of every URL in the text is masked, in any scheme; other text is kept."""
        text = (
            'failed: "postgresql://kraken:s%40cret@db/x?sslmode=require" and PSQL://a:b@c1:5433,c2/x, '
            "postgres://nopw@db postgres://u:@db, not mongodb://u:pw@db"
        )
        self.assertEqual(
            postgres.redact(text),
            'failed: "postgresql://kraken:********@db/x?sslmode=require" and PSQL://a:********@c1:5433,c2/x, '
            "postgres://nopw@db postgres://u:@db, not mongodb://u:pw@db",
        )
        self.assertEqual(postgres.redact("nothing secret at db:5432"), "nothing secret at db:5432")

    def test_redact_special_characters(self):
        """A password with a quote, an angle bracket, an ``@`` or a ``/`` that was not encoded is masked as well."""
        for password in ('pa"ss', "pa'ss", "pa<ss", "pa>ss", "\"'<>", "p@ss", "pa/ss", "100%"):
            with self.subTest(password=password):
                text = f"failed: 'postgres://u:{password}@db:5433/x', \"postgres://db2\" <pgsql://v:other@db3>"
                self.assertEqual(
                    postgres.redact(text),
                    "failed: 'postgres://u:********@db:5433/x', \"postgres://db2\" <pgsql://v:********@db3>",
                )

    def test_encoded_credentials_end_no_url(self):
        """Whitespace, quotes and angle brackets in the credentials are encoded: libpq echoes no URL they cut."""
        encoded = postgres.encode_credentials("postgres://u<1>:pa\"s's\tw x\ny@db/x")
        self.assertEqual(postgres.redact(f"failed: {encoded}"), "failed: postgres://u%3C1%3E:********@db/x")

    def test_redact_is_no_oracle(self):
        """A password outside a URL is left alone, so text chosen by an attacker cannot confirm a guessed password."""
        self.assertEqual(
            postgres.redact("database 's@cret' does not exist at postgres://u:s%40cret@db"),
            "database 's@cret' does not exist at postgres://u:********@db",
        )


class ConnectTests(SimpleTestCase):
    """The options passed to psycopg.connect for every form of the host."""

    def connect(self, host, **config):
        """Connect to a fake server and return the options."""
        server = FakeServer()
        postgres.connect(CONFIG | {"host": host} | config, server.connect)
        return server.connections[0].options

    def expected(self, **options):
        """The options with the defaults."""
        return {
            "host": "db",
            "port": 5432,
            "dbname": "setting_db",
            "user": "setting-user",
            "password": "setting-pw",
            "connect_timeout": 5,
            "options": TIMEOUTS,
            "application_name": "kraken-webui",
        } | options

    def test_hostname(self):
        """The separate settings are used with hostname[:port]."""
        self.assertEqual(self.connect("db"), self.expected())
        self.assertEqual(self.connect("db:5433"), self.expected(port=5433))
        options = self.connect("db", username=None, password="")
        self.assertNotIn("user", options)
        self.assertNotIn("password", options)

    def test_timeout(self):
        """The timeout applies to the connection in whole seconds and to every statement in milliseconds."""
        self.assertEqual(
            self.connect("db", timeout=2.5),
            self.expected(connect_timeout=3, options="-c statement_timeout=2500 -c lock_timeout=2500"),
        )

    def test_url_wins(self):
        """User, password, port and database name of the URL replace the settings, for every scheme."""
        for scheme in ("postgres", "postgresql", "psql", "pgsql", "postgis"):
            self.assertEqual(
                self.connect(f"{scheme}://kraken:s%40cret@db:5433/data"),
                self.expected(port=5433, dbname="data", user="kraken", password="s@cret"),
            )

    def test_missing_parts(self):
        """The parts missing in the URL fall back to the settings and the defaults."""
        self.assertEqual(self.connect("postgres://db"), self.expected())
        self.assertEqual(self.connect("postgres://kraken@db/x"), self.expected(user="kraken", dbname="x"))
        self.assertEqual(self.connect("postgres://:pw@db"), self.expected(password="pw"))

    def test_socket(self):
        """The socket directory is passed as host; without a host, libpq uses its default."""
        self.assertEqual(
            self.connect("postgres://%2Fvar%2Frun%2Fpostgresql:5433/x"),
            self.expected(host="/var/run/postgresql", port=5433, dbname="x"),
        )
        self.assertEqual(
            self.connect("postgres:////var/run/postgresql/x"), self.expected(host="/var/run/postgresql", dbname="x")
        )
        options = self.connect("psql:///x")
        self.assertNotIn("host", options)
        self.assertEqual(options["dbname"], "x")

    def test_several_hosts(self):
        """Several hosts are passed comma-separated, with one port per host; a missing port is the default."""
        self.assertEqual(
            self.connect("postgres://kraken:pw@db1:5433,db2,[::1]:5434/x?target_session_attrs=read-write"),
            self.expected(
                host="db1,db2,::1",
                port="5433,5432,5434",
                user="kraken",
                password="pw",
                dbname="x",
                target_session_attrs="read-write",
            ),
        )
        self.assertEqual(
            self.connect("postgres://%2Fvar%2Frun%2Fpostgresql,db2/x?load_balance_hosts=random"),
            self.expected(host="/var/run/postgresql,db2", port="5432,5432", dbname="x", load_balance_hosts="random"),
        )

    def test_parameters(self):
        """The query parameters are passed on; the timeouts cannot be changed."""
        self.assertEqual(
            self.connect("postgres://db?sslmode=require&application_name=me&options=-c%20search_path%3Dkraken"),
            self.expected(sslmode="require", application_name="me", options=f"-c search_path=kraken {TIMEOUTS}"),
        )

    def test_invalid(self):
        """An invalid host raises ValueError before connecting."""
        server = FakeServer()
        with self.assertRaisesRegex(ValueError, "Must be a hostname"):
            postgres.connect(CONFIG | {"host": "postgres://db:0"}, server.connect)
        self.assertEqual(server.connections, [])
