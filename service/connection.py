"""
Connection tests of the admin settings page.

The tests never raise: every failure is returned as ``{"ok": False, "message": ...}``. The client factories can be
replaced, so that the tests of this module need no network.
"""

import asyncio
import re
import smtplib
import ssl
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import aiomqtt
import pymongo

from realtime.hosts import parse_hosts
from service import mail, mongo_uri, postgres
from service.datapool import DATA_READ_PRIVILEGE, NO_DATA_READ_REASON
from service.effective import config_database_credentials
from service.mongo_errors import error_message

# Upper bound of the timeouts in seconds, so that a test never blocks a request for long.
MAX_TEST_TIMEOUT = 10.0
MQTT_TEST_TIMEOUT = 5.0


def _result(ok: bool, message: str, start: float | None, warning: bool = False) -> dict[str, Any]:
    """
    The result of a test: ``ok``, ``message``, ``latency_ms``, the time since `start` (None: no latency), and
    ``warning``.
    """
    latency_ms = None if start is None else round((time.monotonic() - start) * 1000, 1)
    return {"ok": ok, "message": message, "latency_ms": latency_ms, "warning": warning}


def success(message: str, start: float, warning: bool = False) -> dict[str, Any]:
    """
    Return the result of a test that succeeded: ``ok`` (True), ``message`` (what was reached), ``latency_ms``, the
    time since `start` (:func:`time.monotonic`), and ``warning``: whether the message names something that does not
    work although the connection does.
    """
    return _result(True, message, start, warning)


def failure(message: str) -> dict[str, Any]:
    """
    Return the result of a test that failed: ``ok`` (False), ``message`` (why it failed), ``latency_ms`` (None) and
    ``warning`` (False).
    """
    return _result(False, message, None)


# The actions the web interface needs on the configuration database
REQUIRED_ACTIONS = ("find", "insert", "update", "remove")


def missing_actions(status: dict[str, Any], database: str) -> list[str]:
    """
    Return the actions of REQUIRED_ACTIONS the user may not do on every collection of the database.

    Parameters
    ----------
    status: dict
        The result of the command ``{"connectionStatus": 1, "showPrivileges": True}``.
    database: str
        The name of the configuration database.

    Returns
    -------
    list[str]
        The missing actions. Empty if no user is authenticated (the server does not check access then, or the read
        test fails before).
    """
    info = status.get("authInfo", {})
    if not info.get("authenticatedUsers"):
        return []
    actions: set[str] = set()
    for privilege in info.get("authenticatedUserPrivileges", []):
        resource = privilege.get("resource", {})
        if resource.get("anyResource") or (resource.get("db") in (database, "") and resource.get("collection") == ""):
            actions.update(privilege.get("actions", []))
    if "anyAction" in actions:
        return []
    return [action for action in REQUIRED_ACTIONS if action not in actions]


def check_config_database(config: dict[str, Any], client_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """
    Try to connect to the sensor configuration database. This blocks for at most the timeout of the configuration.

    Parameters
    ----------
    config: dict
        The settings, see :func:`service.effective.config_database_settings`.
    client_factory: callable or None, default=None
        Creates the client. Defaults to :class:`pymongo.MongoClient`.

    Returns
    -------
    dict
        ``ok`` (bool), ``message`` (str) and ``latency_ms`` (float or None if the connection failed).
    """
    timeout_ms = int(min(float(config["timeout"]), MAX_TEST_TIMEOUT) * 1000)
    options: dict[str, Any] = {
        "serverSelectionTimeoutMS": timeout_ms,
        "connectTimeoutMS": timeout_ms,
        "socketTimeoutMS": timeout_ms,
    }
    options.update(config_database_credentials(config))
    start = time.monotonic()
    try:
        client = (client_factory or pymongo.MongoClient)(config["host"], **options)
        try:
            info = client.server_info()
            hello = client.admin.command("hello")
            database = client[config["database"]]
            # Reading fails if the server requires a login; the privileges tell whether the user may write.
            database.list_collection_names()
            status = database.command({"connectionStatus": 1, "showPrivileges": True})
        finally:
            client.close()
    except pymongo.errors.OperationFailure as exc:
        return failure(f"Connected, but the configuration database refused the request: {error_message(exc)}")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # pymongo may echo parts of the URI: never return a password to the browser.
        message = f"Cannot connect to the configuration database: {_mongo_error(exc)}"
        return failure(mongo_uri.redact(message))
    problem = _write_problem(hello, status, config["database"])
    connected = f"Connected to MongoDB {info.get('version', '(unknown version)')}"
    return _result(problem is None, f"{connected}, but {problem}" if problem else f"{connected}.", start)


def _write_problem(hello: dict[str, Any], status: dict[str, Any], database: str) -> str | None:
    """Why the web interface cannot save changes on the connected server, or None if it can."""
    replica_set = hello.get("setName")
    if replica_set and not hello.get("isWritablePrimary"):
        primary = f" The primary is {hello['primary']}." if hello.get("primary") else ""
        return (
            f"to a secondary member of the replica set {replica_set}, which cannot save changes. Connect to the "
            f"replica set instead: remove directConnection=true from the host, or list its members with "
            f"?replicaSet={replica_set}.{primary}"
        )
    missing = missing_actions(status, database)
    if missing:
        return (
            f"the user may not change the database {database} (missing: {', '.join(missing)}). Grant it the role "
            "readWrite on the database."
        )
    return None


# The error of each server in a ServerSelectionTimeoutError, e.g. "db:27017: [Errno 111] Connection refused
# (configured timeouts: ...)". The servers are separated by commas, the topology description follows.
MONGO_SERVER_ERROR = re.compile(
    r"(?:^|,)\s*(?P<server>[^,]+?): (?:\[Errno -?\d+\] )?(?P<error>[^,]+?)(?: \(configured timeouts: [^)]*\))?(?=,)"
)


def _mongo_error(exc: Exception) -> str:
    """
    Shorten the error of a failed MongoDB server selection to the error of the first server, like
    :func:`service.postgres.short_error`. pymongo adds the configured timeouts to each and the description of the
    topology, which repeats them; these are left out, the number of servers tried is given instead.
    """
    if not isinstance(exc, pymongo.errors.ServerSelectionTimeoutError):
        return f"{type(exc).__name__}: {error_message(exc)}"
    text = str(exc).split(", Timeout: ", 1)[0] + ","
    errors = list(MONGO_SERVER_ERROR.finditer(text))
    if not errors:
        return text.removesuffix(",")
    # The address as libpq writes it: "host", port 27017. pymongo writes host:port, IPv6 addresses in brackets.
    host, _, port = errors[0]["server"].rpartition(":")
    message = f'connection to server at "{host.strip("[]")}", port {port} failed: {errors[0]["error"]}'
    return f"{message} ({len(errors)} attempts)" if len(errors) > 1 else message


# The privileges the web interface needs on the table "sensors", and the one it uses on "sensor_data" (false also
# without that table), see the README.
DATA_DATABASE_PRIVILEGES = f"""
    SELECT version(),
           has_table_privilege('sensors', 'SELECT') AND has_table_privilege('sensors', 'INSERT')
               AND has_table_privilege('sensors', 'UPDATE')
               AND has_sequence_privilege(pg_get_serial_sequence('sensors', 'id'), 'USAGE'),
           {DATA_READ_PRIVILEGE}
"""


def check_data_database(config: dict[str, Any], connection_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """
    Try to connect to the sensor data database and check the privileges on the table ``sensors``.

    The user needs ``SELECT``, ``INSERT`` and ``UPDATE`` on ``sensors`` and ``USAGE`` on the sequence of its ``id``.
    A missing ``SELECT`` on ``sensor_data`` does not fail the test: it is named in the message, as a warning.

    Parameters
    ----------
    config: dict
        The settings, see :func:`service.effective.data_database_settings`.
    connection_factory: callable or None, default=None
        Opens the connection, see :func:`service.postgres.connect`.

    Returns
    -------
    dict
        ``ok`` (bool), ``message`` (str), ``latency_ms`` (float or None if the connection failed) and ``warning``
        (bool).
    """
    if not config["host"]:
        return failure("No host is configured.")
    start = time.monotonic()
    try:
        timeout = min(float(config["timeout"]), MAX_TEST_TIMEOUT)
        with postgres.connect(config | {"timeout": timeout}, connection_factory) as connection:
            # The table check comes first: the privilege functions fail if the table does not exist.
            if not connection.execute("SELECT to_regclass('sensors') IS NOT NULL").fetchone()[0]:
                return failure(f"Connected, but the database {config['database']!r} has no table sensors.")
            version, privileged, reads_data = connection.execute(DATA_DATABASE_PRIVILEGES).fetchone()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Never return the password of a URL to the browser.
        return failure(postgres.redact(f"Cannot connect to the sensor data database: {postgres.short_error(exc)}"))
    if not privileged:
        return failure(
            "Connected, but the user lacks SELECT, INSERT or UPDATE on the table sensors or USAGE on its id sequence."
        )
    connected = f"Connected to {' '.join(str(version).split()[:2])}."
    return success(connected if reads_data else f"{connected} {NO_DATA_READ_REASON}", start, warning=not reads_data)


async def check_mqtt(
    config: dict[str, Any], client_factory: Callable[..., Any] | None = None, timeout: float = MQTT_TEST_TIMEOUT
) -> dict[str, Any]:
    """
    Try to connect to the MQTT brokers in turn, until one connection succeeds. The connection is closed right away. If
    the certificate of the broker was not checked (``MQTT_TLS_INSECURE``), the message says so, as a warning.

    Parameters
    ----------
    config: dict
        The settings, see :func:`service.effective.mqtt_settings`.
    client_factory: callable or None, default=None
        Creates the client. Defaults to :class:`aiomqtt.Client`.
    timeout: float, default=MQTT_TEST_TIMEOUT
        The timeout per broker in seconds.

    Returns
    -------
    dict
        ``ok`` (bool), ``message`` (str), ``latency_ms`` (float or None if no connection succeeded) and ``warning``
        (bool).
    """
    factory = client_factory or aiomqtt.Client
    try:
        hosts = parse_hosts(config["hosts"] or "")
    except ValueError as exc:
        return failure(str(exc))
    insecure = config["tls_insecure"]
    errors = []
    for host in hosts:
        start = time.monotonic()
        try:
            async with asyncio.timeout(timeout):
                async with factory(
                    **host.client_args(insecure),
                    username=config.get("username") or None,
                    password=config.get("password") or None,
                    identifier=f"kraken-webui-test-{uuid4().hex[:12]}",
                    timeout=timeout,
                ):
                    pass
        except TimeoutError:
            errors.append(f"{host}: timed out after {timeout:g} s")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            errors.append(f"{host}: {type(exc).__name__}: {exc}")
        else:
            unchecked = host.tls and insecure
            note = " Its certificate was not checked (MQTT_TLS_INSECURE)." if unchecked else ""
            return success(f"Connected to MQTT broker {host}.{note}", start, warning=unchecked)
    return failure("Cannot connect to the MQTT broker. " + "; ".join(errors))


def check_email(config: dict[str, Any], smtp_factory: Callable[..., Any] | None = None) -> dict[str, Any]:
    """
    Connect to the SMTP server and sign in, without sending an email. The connection is closed right away.

    Parameters
    ----------
    config: dict
        The settings, see :func:`service.effective.email_settings`.
    smtp_factory: callable or None, default=None
        Creates the client from the host, the port, the timeout and, for SSL, the TLS context. Defaults to
        :class:`smtplib.SMTP_SSL` for SSL and :class:`smtplib.SMTP` otherwise.

    Returns
    -------
    dict
        ``ok`` (bool), ``message`` (str) and ``latency_ms`` (float or None).
    """
    host, port, security = config["host"], config["port"], config["security"]
    if not host:
        return failure("No SMTP server is set.")
    timeout = min(config["timeout"], MAX_TEST_TIMEOUT)
    context = ssl.create_default_context()
    start = time.monotonic()
    try:
        if security == "SSL":
            client = (smtp_factory or smtplib.SMTP_SSL)(host, port, timeout=timeout, context=context)
        else:
            client = (smtp_factory or smtplib.SMTP)(host, port, timeout=timeout)
        try:
            if security == "STARTTLS":
                client.starttls(context=context)
            if config["username"]:
                client.login(config["username"], config["password"] or "")
        finally:
            client.close()
    except smtplib.SMTPAuthenticationError as exc:
        return failure(f"Connected to the SMTP server {host}:{port}, but {mail.describe_error(exc)}.")
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return failure(f"Cannot connect to the SMTP server {host}:{port}: {mail.describe_error(exc, host)}.")
    signed_in = f", signed in as {config['username']}" if config["username"] else ""
    encryption = {"STARTTLS": " with STARTTLS", "SSL": " with SSL"}.get(security, " without encryption")
    return success(f"Connected to {host}:{port}{encryption}{signed_in}.", start)
