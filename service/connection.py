"""
Connection tests of the admin settings page.

The tests never raise: every failure is returned as ``{"ok": False, "message": ...}``. The client factories can be
replaced, so that the tests of this module need no network.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import aiomqtt
import pymongo

from realtime.mqtt import format_host, parse_hosts
from service.effective import config_database_credentials, redact_config_database

# Upper bound of the timeouts in seconds, so that a test never blocks a request for long.
MAX_TEST_TIMEOUT = 10.0
MQTT_TEST_TIMEOUT = 5.0


def _latency_ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 1)


def _failure(message: str) -> dict[str, Any]:
    return {"ok": False, "message": message, "latency_ms": None}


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
    factory = client_factory or pymongo.MongoClient
    timeout_ms = int(min(float(config["timeout"]), MAX_TEST_TIMEOUT) * 1000)
    options: dict[str, Any] = {
        "serverSelectionTimeoutMS": timeout_ms,
        "connectTimeoutMS": timeout_ms,
        "socketTimeoutMS": timeout_ms,
    }
    options.update(config_database_credentials(config))
    start = time.monotonic()
    try:
        client = factory(config["host"], **options)
        try:
            info = client.server_info()
        finally:
            client.close()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # pymongo may echo parts of the URI: never return a password to the browser.
        message = f"Cannot connect to the configuration database: {type(exc).__name__}: {exc}"
        return _failure(redact_config_database(message, config))
    return {
        "ok": True,
        "message": f"Connected to MongoDB {info.get('version', '(unknown version)')}.",
        "latency_ms": _latency_ms(start),
    }


async def check_mqtt(
    config: dict[str, Any], client_factory: Callable[..., Any] | None = None, timeout: float = MQTT_TEST_TIMEOUT
) -> dict[str, Any]:
    """
    Try to connect to the MQTT brokers in turn, until one connection succeeds. The connection is closed right away.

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
        ``ok`` (bool), ``message`` (str) and ``latency_ms`` (float or None if no connection succeeded).
    """
    factory = client_factory or aiomqtt.Client
    try:
        hosts = parse_hosts(config["hosts"] or "")
    except ValueError as exc:
        return _failure(str(exc))
    errors = []
    for host in hosts:
        start = time.monotonic()
        try:
            async with asyncio.timeout(timeout):
                async with factory(
                    hostname=host[0],
                    port=host[1],
                    username=config.get("username") or None,
                    password=config.get("password") or None,
                    identifier=f"kraken-webui-test-{uuid4().hex[:12]}",
                    timeout=timeout,
                ):
                    pass
        except TimeoutError:
            errors.append(f"{format_host(host)}: timed out after {timeout:g} s")
        except Exception as exc:  # pylint: disable=broad-exception-caught
            errors.append(f"{format_host(host)}: {type(exc).__name__}: {exc}")
        else:
            return {
                "ok": True,
                "message": f"Connected to MQTT broker {format_host(host)}.",
                "latency_ms": _latency_ms(start),
            }
    return _failure("Cannot connect to the MQTT broker. " + "; ".join(errors))
