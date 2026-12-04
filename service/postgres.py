"""
The connection to the sensor data database (PostgreSQL) of the database logger.

The settings are those of :func:`service.effective.data_database_settings`. The host is given like ``DATABASE_HOST``
of the database logger: ``hostname`` or ``hostname:port``, the default port is 5432.
"""

import re
from collections.abc import Callable
from typing import Any

import psycopg

DEFAULT_PORT = 5432
# Seconds to wait for the connection and for every statement, so that a request never blocks for long.
TIMEOUT = 5
# A hostname (letters, digits, "-", "." and "_" as in Docker service names) or an IPv4 address, with an optional port.
HOST_PATTERN = re.compile(
    r"^(?P<hostname>[0-9A-Za-z_](?:[0-9A-Za-z_.-]{0,253}[0-9A-Za-z_.])?)(?::(?P<port>[0-9]{1,5}))?$"
)


def parse_host(host: str) -> tuple[str, int]:
    """
    Split a host into the hostname and the port.

    Parameters
    ----------
    host: str
        ``hostname`` or ``hostname:port``.

    Returns
    -------
    tuple of str and int
        The hostname and the port, :data:`DEFAULT_PORT` if none is given.

    Raises
    ------
    ValueError
        If the host is not a hostname with an optional port between 1 and 65535.
    """
    match = HOST_PATTERN.match(host.strip())
    port = int(match["port"]) if match is not None and match["port"] is not None else DEFAULT_PORT
    if match is None or not 1 <= port <= 65535:
        raise ValueError("Must be a hostname or hostname:port, with a port between 1 and 65535.")
    return match["hostname"], port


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
    hostname, port = parse_host(config["host"])
    options: dict[str, Any] = {
        "host": hostname,
        "port": port,
        "dbname": config["database"],
        "connect_timeout": TIMEOUT,
        "options": f"-c statement_timeout={TIMEOUT * 1000} -c lock_timeout={TIMEOUT * 1000}",
        "application_name": "kraken-webui",
    }
    if config.get("username"):
        options["user"] = config["username"]
    if config.get("password"):
        options["password"] = config["password"]
    return (connection_factory or psycopg.connect)(**options)
