"""
The connection to the sensor data database (PostgreSQL).

The settings are those of :func:`service.effective.data_database_settings`. The host (``DATABASE_HOST``) is one of:

* ``hostname`` or ``hostname:port``, e.g. ``db:5433``.
* A URL in the format of the database URLs of django-environ, parsed the same way (:func:`_url_config`):
  ``scheme://[user[:password]@]host[:port][/dbname][?params]`` with the scheme ``postgres``, ``postgresql``,
  ``psql``, ``pgsql`` or ``postgis``, e.g. ``postgres://kraken:s%40cret@db:5433/sensors?sslmode=require``.
  The host may be a bracketed IPv6 address (``[::1]``), or left out (``postgres:///sensors``) for the default of libpq
  (its default UNIX domain socket, or ``PGHOST``).
* A URL with the directory of a UNIX domain socket instead of the host name, either percent-encoded,
  ``postgres://%2Fvar%2Frun%2Fpostgresql:5433/sensors``, or as an absolute path after the ``//``,
  ``postgres:////var/run/postgresql/sensors`` and ``postgres://kraken:s%40cret@//var/run/postgresql/sensors``. The
  last path segment is the database name. The "``postgres://path/dbname``" of the django-environ documentation means
  this form: ``path`` is an absolute path, so the URL has four slashes; ``postgres://path/dbname`` itself connects to
  the host named ``path``.
* A URL with several hosts, as libpq takes them: ``postgres://kraken@db1:5433,db2,[::1]:5434/sensors`` or
  ``postgres://%2Fvar%2Frun%2Fpostgresql,db2/sensors?target_session_attrs=read-write``. Each host is a hostname, a
  bracketed IPv6 address or a percent-encoded socket directory with its own optional port (default 5432). libpq tries
  them in order, see ``target_session_attrs`` and ``load_balance_hosts``. urllib cannot split such a list, so it is
  parsed here (:func:`_host_list`).

Values in the URL win: its user, password, port and database name replace the separate settings
(:func:`url_parts`). Missing parts fall back to these settings and to the defaults: port 5432, the database name of
the settings (default ``sensors``). The query parameters are passed to :func:`psycopg.connect` as libpq parameters
(e.g. ``sslmode``, ``sslrootcert``, ``target_session_attrs``, ``options``), empty values are ignored. Not allowed in
the query: the parts of the URL itself (``host``, ``port``, ``dbname``, ``user``, ``password``), ``sslpassword``
(it would be shown in clear text), ``connect_timeout`` (set by ``DATABASE_TIMEOUT``) and the Django settings that
django-environ reads from the query of a database URL (``conn_max_age`` and the like). ``hostname[:port]`` without a
scheme is always a single host.

The credentials are percent-encoded, masked and redacted like those of the MongoDB connection string, see
:mod:`service.uri_credentials`.
"""

import ipaddress
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote, unquote_plus, urlparse, urlsplit

import psycopg
from psycopg.conninfo import make_conninfo

from service.uri_credentials import UriCredentials

DEFAULT_PORT = 5432
SCHEMES = ("postgres://", "postgresql://", "psql://", "pgsql://", "postgis://")
URIS = UriCredentials(SCHEMES)
encode_credentials = URIS.encode_credentials
mask = URIS.mask
is_masked = URIS.is_masked
unmask = URIS.unmask
redact = URIS.redact

# A hostname (letters, digits, "-", "." and "_" as in Docker service names) or an IPv4 address.
HOSTNAME = r"[0-9A-Za-z_](?:[0-9A-Za-z_.-]{0,253}[0-9A-Za-z_.])?"
HOSTNAME_PATTERN = re.compile(f"^{HOSTNAME}$")
# The same with an optional port.
HOST_PATTERN = re.compile(f"^(?P<hostname>{HOSTNAME})(?::(?P<port>[0-9]{{1,5}}))?$")
FORMS = (
    "hostname or hostname:port, or a URL postgres://[user[:password]@]host[:port][,host[:port]...][/dbname][?params] "
    "(also postgresql://, psql://, pgsql:// or postgis://)"
)
INVALID = f"Must be a {FORMS}, with a port between 1 and 65535."
# The Django settings that django-environ reads from the query string of a database URL: refused, see the docstring.
DJANGO_PARAMETERS = {
    "CONN_MAX_AGE",
    "ATOMIC_REQUESTS",
    "AUTOCOMMIT",
    "DISABLE_SERVER_SIDE_CURSORS",
    "CONN_HEALTH_CHECKS",
}
# Query parameters that are not passed on, with the reason.
RESERVED_PARAMETERS = {
    "host": "Put the host into the URL itself, not into the query string.",
    "port": "Put the port into the URL itself, not into the query string.",
    "dbname": "Put the database name into the path of the URL, not into the query string.",
    "user": "Put the user into the URL (user@host), not into the query string.",
    "password": "Put the password into the URL (user:password@host) or the password setting, not into the query.",
    "sslpassword": "sslpassword is not supported: it would be shown in clear text.",
    "connect_timeout": "Set the timeout with DATABASE_TIMEOUT or on the settings page, not in the query string.",
}


@dataclass(frozen=True)
class Target:
    """
    The parsed host. The parts that are None are taken from the separate settings or the defaults.

    Parameters
    ----------
    host: str or None
        The hostname, IP address or directory of the UNIX domain socket. None for the default of libpq.
    port: int or None
        The port.
    user, password, dbname: str or None
        The credentials and the database name of a URL.
    options: dict
        The libpq parameters of the query string of a URL.
    hosts: tuple
        The hosts and ports (None for the default) of a URL with several hosts. ``host`` and ``port`` are None then.
    """

    host: str | None
    port: int | None = None
    user: str | None = None
    password: str | None = None
    dbname: str | None = None
    options: dict[str, Any] = field(default_factory=dict)
    hosts: tuple[tuple[str, int | None], ...] = ()


def is_url(host: str | None) -> bool:
    """Return True if the host is a PostgreSQL URL (any letter case of the scheme)."""
    return host is not None and URIS.scheme_length(host.strip()) is not None


def parse_host(host: str) -> Target:
    """
    Parse the host, see the module docstring.

    Parameters
    ----------
    host: str
        ``hostname``, ``hostname:port`` or a PostgreSQL URL.

    Returns
    -------
    Target
        The parsed host.

    Raises
    ------
    ValueError
        If the host is invalid. The message never contains the password.
    """
    host = host.strip()
    if is_url(host):
        return _parse_url(encode_credentials(host))
    if "://" in host:
        raise ValueError(f"Unsupported scheme. {INVALID}")
    match = HOST_PATTERN.match(host)
    port = int(match["port"]) if match is not None and match["port"] is not None else DEFAULT_PORT
    if match is None or not 1 <= port <= 65535:
        raise ValueError(INVALID)
    return Target(match["hostname"], port)


def _parse_url(url: str) -> Target:
    """Parse a URL with encoded credentials. The messages of the exceptions never contain the password."""
    if "#" in url or any(character.isspace() for character in url):
        raise ValueError(f"A URL must not contain spaces or #. {INVALID}")
    start = URIS.scheme_length(url) or 0
    end = min((index for index in (url.find("/", start), url.find("?", start)) if index >= 0), default=len(url))
    userinfo, at, hostinfo = url[start:end].rpartition("@")
    hosts: tuple[tuple[str, int | None], ...] = ()
    if "," in hostinfo:
        # urllib rejects an IPv6 address after the first host: the list is parsed on its own, the rest of the URL with
        # a placeholder host.
        hosts = _host_list(hostinfo)
        url = url[:start] + userinfo + at + "localhost" + url[end:]
    try:
        split = urlsplit(url)
        port = None if hosts else split.port
        config = _url_config(url)
    except ValueError:  # An invalid port or IPv6 address; the message of urllib may quote the URL
        raise ValueError(INVALID) from None
    if port == 0:
        raise ValueError(INVALID)
    django_settings = sorted(key.lower() for key in config["options"] if key.upper() in DJANGO_PARAMETERS)
    if django_settings:
        raise ValueError(f"Not a connection parameter: {', '.join(django_settings)}.")
    return Target(
        None if hosts else _url_host(config["host"]),
        port,
        config["user"],
        config["password"],
        config["dbname"],
        _parameters(config["options"]),
        hosts,
    )


def _url_config(url: str) -> dict[str, Any]:
    """
    Split a URL with one host into its host (as given, lower case), user, password, database name and query
    parameters, the same way as the database URLs of django-environ (``Env.db_url_config``, used before): an
    absolute path after the host (``postgres:////var/run/postgresql/sensors``) is the directory of a socket and the
    database name. The parts that are left out are None (the host an empty string).
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    dbname = unquote_plus(parsed.path[1:])
    if dbname.startswith("/"):
        host, dbname = dbname.rsplit("/", 1)
    query = parse_qs(parsed.query)
    return {
        "host": host,
        "user": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
        "dbname": dbname or None,
        "options": {key: _number(values[0]) for key, values in query.items()},
    }


def _number(value: str) -> Any:
    """
    Return a parameter of digits as a number, like django-environ. Like django-environ, reject a value that Python
    counts as digits but that are not 0-9 (e.g. "²" or "1²"): int() cannot read it.
    """
    if not value.isdigit():
        return value
    if not value.isascii():
        raise ValueError("Not a number of the digits 0-9")
    return int(value)


def _host_list(hostinfo: str) -> tuple[tuple[str, int | None], ...]:
    """
    Parse the comma-separated hosts of a URL like libpq: ``host[:port]``, ``[IPv6][:port]`` or a percent-encoded socket
    directory with an optional port. The messages never quote the URL.
    """
    hosts = []
    for entry in hostinfo.split(","):
        if entry.startswith("["):
            host, bracket, rest = entry[1:].partition("]")
            if not bracket or rest[:1] not in ("", ":"):
                raise ValueError(f"Invalid IPv6 address in the host list. {INVALID}")
            try:
                ipaddress.IPv6Address(host)
            except ValueError:
                raise ValueError(f"Invalid IPv6 address in the host list. {INVALID}") from None
            port = rest[1:]
        else:
            raw, _, port = entry.partition(":")
            host = unquote(raw)
            if not host:
                raise ValueError(f"The host list must not contain empty hosts. {INVALID}")
            if "," in host or not (host.startswith("/") or HOSTNAME_PATTERN.match(host)):
                raise ValueError(f"Invalid hostname in the host list. {INVALID}")
        if port and not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
            raise ValueError(f"Invalid port in the host list. {INVALID}")
        hosts.append((host, int(port) if port else None))
    return tuple(hosts)


def _url_host(host: str) -> str | None:
    """Check the host of a URL as split by :func:`_url_config`, decode a percent-encoded socket directory."""
    if host[:3].upper() == "%2F":
        host = unquote(host)
    if not host:
        return None
    if "," in host:  # Only possible in a socket directory: libpq would take it for two hosts
        raise ValueError(f"A socket directory must not contain a comma. {INVALID}")
    if host.startswith("/"):
        return host
    if ":" in host:  # A bracketed IPv6 address, checked by urlsplit
        return host
    if not HOSTNAME_PATTERN.match(host):
        raise ValueError(f"Invalid hostname. {INVALID}")
    return host


def _parameters(options: dict[str, Any]) -> dict[str, Any]:
    """Check the query parameters of a URL and drop the empty ones."""
    parameters = {key: value for key, value in options.items() if value not in ("", None)}
    for key, value in parameters.items():
        if key in RESERVED_PARAMETERS:
            raise ValueError(RESERVED_PARAMETERS[key])
        try:
            make_conninfo("", **{key: str(value)})
        except psycopg.ProgrammingError:
            raise ValueError(f"Unknown connection parameter in the query string: {key}.") from None
    return parameters


def url_parts(host: str | None) -> set[str]:
    """
    Return the settings that the host replaces: the keys ``username``, ``password`` and ``database`` of the settings
    dict, for the user, the password and the database name given in the URL.

    Parameters
    ----------
    host: str or None
        The host.

    Returns
    -------
    set of str
        The replaced settings. Empty if the host is no URL or invalid.
    """
    if not is_url(host):
        return set()
    assert host is not None
    try:
        target = parse_host(host)
    except ValueError:
        return set()
    parts = {"username": target.user, "password": target.password, "database": target.dbname}
    return {key for key, part in parts.items() if part is not None}


def short_error(exc: Exception) -> str:
    """
    Shorten the error of a failed PostgreSQL connection to its first line. libpq adds a hint on a line of its own and,
    if several addresses were tried, every failure again; these are left out, the number of attempts is given instead.
    """
    if not isinstance(exc, psycopg.OperationalError):
        return f"{type(exc).__name__}: {exc}"
    lines = str(exc).splitlines()
    message = lines[0].removeprefix("connection failed: ") if lines else type(exc).__name__
    attempts = sum(1 for line in lines if line.startswith("- host: "))
    return f"{message} ({attempts} attempts)" if attempts > 1 else message


def connection_options(config: dict[str, Any]) -> dict[str, Any]:
    """
    Return the connection parameters of the sensor data database for :func:`psycopg.connect`.

    The parts of a URL win over the separate settings, see the module docstring.

    Parameters
    ----------
    config: dict
        The settings, see :func:`service.effective.data_database_settings`. The host must be set.

    Returns
    -------
    dict
        The keyword arguments of :func:`psycopg.connect`.

    Raises
    ------
    ValueError
        If the host is invalid.
    """
    target = parse_host(config["host"])
    # The timeout applies to the connection and to every statement, so that a request never blocks for long.
    # libpq only takes whole seconds for connect_timeout.
    timeout = float(config["timeout"])
    timeout_ms = round(timeout * 1000)
    timeouts = f"-c statement_timeout={timeout_ms} -c lock_timeout={timeout_ms}"
    options: dict[str, Any] = {
        "port": target.port or DEFAULT_PORT,
        "dbname": target.dbname or config["database"],
        "application_name": "kraken-webui",
    }
    # The parameters of the URL win, but the timeouts of options come last, so that they cannot be changed.
    options |= target.options
    options |= {
        "connect_timeout": math.ceil(timeout),
        "options": " ".join(filter(None, [str(target.options.get("options", "")), timeouts])),
    }
    if target.hosts:  # One port per host, as libpq expects
        options["host"] = ",".join(host for host, _ in target.hosts)
        options["port"] = ",".join(str(port or DEFAULT_PORT) for _, port in target.hosts)
    elif target.host is not None:
        options["host"] = target.host
    user = target.user or config.get("username")
    password = target.password or config.get("password")
    if user:
        options["user"] = user
    if password:
        options["password"] = password
    return options


def connect(config: dict[str, Any], connection_factory: Callable[..., Any] | None = None) -> Any:
    """
    Open a connection to the sensor data database. The caller closes it.

    Parameters
    ----------
    config: dict
        The settings, see :func:`service.effective.data_database_settings`. The host must be set.
    connection_factory: callable or None, default=None
        Opens the connection. Defaults to :func:`psycopg.connect`.

    Returns
    -------
    psycopg.Connection
        The connection, outside of a transaction.

    Raises
    ------
    ValueError
        If the host is invalid.
    psycopg.Error
        If the connection fails.
    """
    return (connection_factory or psycopg.connect)(**connection_options(config))
