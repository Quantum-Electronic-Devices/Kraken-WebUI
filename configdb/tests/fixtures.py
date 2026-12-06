"""Realistic documents of the configuration database, modelled after the test fixtures of the Kraken sensor daemon."""

from typing import Any

import mongomock

from configdb.datadb import DataDatabase
from configdb.repository import ConfigRepository
from service.tests.fake_postgres import FakeServer


class FakeDataDatabase(DataDatabase):
    """The sensor data database on a fake server, independent of the effective settings."""

    def __init__(self, server: FakeServer) -> None:
        super().__init__(server.connect)
        self.server = server

    def _run(self, action: Any) -> Any:
        with self.server.connect() as connection:
            return action(connection)


def make_repository(**client_options: Any) -> ConfigRepository:
    """Create a repository backed by an empty in-memory database and an empty fake sensor data database."""
    return ConfigRepository(mongomock.MongoClient(**client_options), "sensor_config", FakeDataDatabase(FakeServer()))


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


def tinkerforge_data(**changes: Any) -> dict[str, Any]:
    """A Tinkerforge bricklet with one sensor and a function called on connect."""
    data = {
        "uid": 12345,
        "label": "Bricklet",
        "config": {"0": {"interval": 1, "topic": "sensors/t", "unit": "K"}},
        "on_connect": [{"function": "set_status_led_config", "args": [0], "timeout": 1}],
    }
    return data | changes


def labnode_data(**changes: Any) -> dict[str, Any]:
    """A LabNode with one sensor."""
    data = {
        "uid": 42,
        "label": "LabNode",
        "config": {"16": {"interval": 1000, "topic": "sensors/labnode", "unit": "V", "timeout": 1.5}},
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
        "topic": "sensors/dmm",
        "unit": "V",
    }
    return data | changes
