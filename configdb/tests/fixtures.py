"""Realistic documents of the configuration database, modelled after the test fixtures of the Kraken sensor daemon."""

from typing import Any

import mongomock

from configdb.datadb import DataDatabase
from configdb.repository import ConfigRepository
from service.tests.fake_postgres import FakeServer


def make_repository(**client_options: Any) -> ConfigRepository:
    """Create a repository backed by empty in-memory fakes of the configuration and the sensor data database."""
    return ConfigRepository(
        mongomock.MongoClient(**client_options), "sensor_config", DataDatabase(FakeServer().connect)
    )


def host_data(**changes: Any) -> dict[str, Any]:
    """A sensor host (a GPIB ethernet gateway)."""
    data = {
        "hostname": "192.0.2.1",
        "port": 1234,
        "pad": None,
        "driver": "generic_ethernet2",
        "reconnect_interval": 1,
        "label": "Host",
    }
    return data | changes


def gpib_host_data(**changes: Any) -> dict[str, Any]:
    """A device on a GPIB board of the computer (Linux-GPIB)."""
    data = {"board": "gpib0", "pad": 5, "driver": "linux-gpib", "reconnect_interval": 1, "label": "GPIB device"}
    return data | changes


def tinkerforge_data(**changes: Any) -> dict[str, Any]:
    """A Tinkerforge bricklet with one channel and a function called on connect."""
    data = {
        "uid": 12345,
        "label": "Bricklet",
        "channels": [{"sid": 0, "interval": 1, "topic": "sensors/t", "unit": "K"}],
        "on_connect": [{"function": "set_status_led_config", "args": [0], "timeout": 1}],
    }
    return data | changes


def labnode_data(**changes: Any) -> dict[str, Any]:
    """A LabNode with one channel."""
    data = {
        "uid": 42,
        "label": "LabNode",
        "channels": [{"sid": 16, "interval": 1000, "topic": "sensors/labnode", "unit": "V", "timeout": 1.5}],
    }
    return data | changes


def generic_data(host_id: str, **changes: Any) -> dict[str, Any]:
    """A GPIB multimeter attached to a sensor host."""
    data = {
        "host": host_id,
        "driver": "generic_gpib",
        "interval": 1,
        "label": "DMM",
        "on_connect": [{"function": "write", "args": ["*RST"], "timeout": 1}],
        "on_read": {"function": "query", "args": ["READ?"], "kwargs": {"length": 100}, "timeout": 3},
        "on_after_read": [],
        "channels": [{"sid": 0, "topic": "sensors/dmm", "unit": "V"}],
    }
    return data | changes
