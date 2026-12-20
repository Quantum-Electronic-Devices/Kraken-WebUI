"""
The rows of the channels of the sensors in the table ``sensors`` of the sensor data database (PostgreSQL).

A value received from MQTT is stored only if the table ``sensors`` has an enabled row for the uuid and the sid of the
sensor::

    INSERT INTO sensor_data (time, sensor_id, value)
    VALUES ($1, (SELECT id FROM sensors WHERE uuid=$2 and sensor_sid=$3 and enabled), $4)

The channels are the entries of ``config`` of Tinkerforge and LabNode sensors, keyed by their sid, and the generic
sensors themselves (sid 0). Every channel has a row, disabled by default. The ``database`` section of a channel
(``{"enabled": bool, "label": str}``, see :class:`configdb.schema.DatabaseConfigModel`) is not stored in the
configuration database: it is read from the row when a sensor is read, and written to the row when the sensor is
saved:

* A channel with a section: its row gets the label and is enabled or disabled. A sensor keeps its uuid forever, so an
  existing row is reused: the enabled one, otherwise the newest.
* A channel without a section, e.g. sent by a client that does not know it: its row is kept as it is.
* A channel without a row gets one, disabled and with an empty label unless its section says otherwise.
* The rows of channels the sensor no longer has, and all rows of a deleted sensor, are disabled. Rows are never
  deleted, the stored data references them.

The configuration database is written first. If the sensor data database is not configured, cannot be reached or
refuses the write, the configuration is saved all the same and the rows are left as they are; saving the sensor again
later creates the missing rows.

The web interface needs ``SELECT``, ``INSERT`` and ``UPDATE`` on ``sensors`` and ``USAGE`` on the sequence of its
``id``. With ``SELECT`` on ``sensor_data`` it also tells which sensors have stored data (:data:`WITH_DATA`), which the
delete dialog of the configuration editor asks for; ``sensor_data`` needs an index on ``sensor_id`` for that.

Changes of the configuration made outside the web interface (e.g. with mongosh) do not change the rows.
"""

from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

import psycopg
from pydantic import BaseModel

from service import datapool
from service.datapool import DataDatabaseError, DataDatabaseNotConfigured, data_error

# The key of the section of a channel in the documents of the API
SECTION = "database"


__all__ = [
    "ChannelState",
    "DataDatabase",
    "DataDatabaseError",
    "DataDatabaseNotConfigured",
    "channel_keys",
    "has_channels",
    "insert_states",
    "requested_states",
]


@dataclass(frozen=True)
class ChannelState:
    """
    The ``database`` section of a channel, the state of its row.

    Parameters
    ----------
    enabled: bool, default=False
        Whether the data is stored.
    label: str, default=""
        The label of the row.
    """

    enabled: bool = False
    label: str = ""


# The state of a channel without a row
DEFAULT_STATE = ChannelState()


def has_channels(model: type[BaseModel]) -> bool:
    """Return True for the models of sensors, whose channels have a row in the sensor data database."""
    return SECTION in model.model_fields or "config" in model.model_fields


def channel_keys(model: type[BaseModel], document: Mapping[str, Any]) -> dict[int, str | None]:
    """
    Return the channels of a document.

    Parameters
    ----------
    model: type[BaseModel]
        The model of the collection.
    document: Mapping
        The document, as returned by the API or validated.

    Returns
    -------
    dict
        The key of each channel in ``config`` by its sid, None for a generic sensor (sid 0). Entries of ``config``
        that are no objects and keys that are not integers are left out.
    """
    if SECTION in model.model_fields:
        return {0: None}
    config = document.get("config")
    channels: dict[int, str | None] = {}
    if isinstance(config, Mapping):
        for key, channel in config.items():
            try:
                sid = int(key)
            except ValueError:
                continue
            if isinstance(channel, Mapping | BaseModel):
                channels[sid] = key
    return channels


def requested_states(model: BaseModel) -> dict[int, ChannelState | None]:
    """
    Return the sections of the channels of a validated document.

    Returns
    -------
    dict
        By sid: the section, None if the channel has none.
    """

    def state(owner: BaseModel) -> ChannelState | None:
        if SECTION not in owner.model_fields_set:
            return None
        section = getattr(owner, SECTION)
        return ChannelState(section.enabled, section.label)

    if SECTION in type(model).model_fields:
        return {0: state(model)}
    config = getattr(model, "config", None) or {}
    return {sid: state(config[key]) for sid, key in channel_keys(type(model), {"config": config}).items()}


def insert_states(model: type[BaseModel], document: dict[str, Any], states: Mapping[int, ChannelState]) -> None:
    """
    Add the ``database`` section to every channel of a document of the API, :data:`DEFAULT_STATE` for channels without
    a row.
    """
    for sid, key in channel_keys(model, document).items():
        owner = document if key is None else document["config"][key]
        owner[SECTION] = asdict(states.get(sid, DEFAULT_STATE))


# The rows of a sensor. Of several rows of a channel the last one counts: the enabled one, otherwise the newest.
READ_ROWS = "SELECT sensor_sid, label, enabled FROM sensors WHERE uuid = %s ORDER BY sensor_sid, enabled, id"

FIND_ROW = """
    SELECT id, label, enabled FROM sensors WHERE uuid = %s AND sensor_sid = %s
    ORDER BY enabled DESC, id DESC LIMIT 1 FOR UPDATE
"""

INSERT_ROW = "INSERT INTO sensors (label, enabled, sensor_sid, uuid) VALUES (%s, %s, %s, %s)"

UPDATE_ROW = "UPDATE sensors SET label = %s, enabled = %s WHERE id = %s"

DISABLE_CHANNEL = "UPDATE sensors SET enabled = false WHERE uuid = %s AND sensor_sid = %s AND enabled"

# The rows of the channels the sensor does not have (any longer)
DISABLE_OTHERS = "UPDATE sensors SET enabled = false WHERE uuid = %s AND enabled AND NOT (sensor_sid = ANY(%s))"

# The sensors, of those given, a row of which has stored data. Needs SELECT on sensor_data and an index on sensor_id.
WITH_DATA = """
    SELECT DISTINCT s.uuid FROM sensors s
    WHERE s.uuid = ANY(%s) AND EXISTS (SELECT 1 FROM sensor_data d WHERE d.sensor_id = s.id)
"""


def read_rows(connection: Any, uuid: UUID) -> dict[int, ChannelState]:
    """Return the state of the rows of a sensor by sid."""
    rows = connection.execute(READ_ROWS, (uuid,)).fetchall()
    return {sid: ChannelState(enabled, label) for sid, label, enabled in rows}


def write_rows(connection: Any, uuid: UUID, states: Mapping[int, ChannelState | None]) -> None:
    """
    Write the rows of a sensor in the current transaction of ``connection``.

    Parameters
    ----------
    connection: psycopg.Connection
        The connection.
    uuid: UUID
        The id of the configuration document, the uuid of the sensor.
    states: Mapping
        The result of :func:`requested_states`. The rows of the other channels are disabled.
    """
    for sid, state in states.items():
        row = connection.execute(FIND_ROW, (uuid, sid)).fetchone()
        if row is None:
            state = state or DEFAULT_STATE
            connection.execute(INSERT_ROW, (state.label, state.enabled, sid, uuid))
            continue
        if state is None:
            continue
        if not state.enabled:  # Including other enabled rows of the channel
            connection.execute(DISABLE_CHANNEL, (uuid, sid))
        if (row[1], row[2]) != (state.label, state.enabled):
            connection.execute(UPDATE_ROW, (state.label, state.enabled, row[0]))
    connection.execute(DISABLE_OTHERS, (uuid, list(states)))


class DataDatabase:
    """
    The rows of the sensors in the sensor data database.

    Parameters
    ----------
    connection: callable, default=service.datapool.connection
        Returns a context manager with a connection in a transaction, which is committed if the block succeeds and
        rolled back otherwise.
    """

    def __init__(self, connection: Callable[[], AbstractContextManager[Any]] = datapool.connection) -> None:
        self.connection = connection

    def _run(self, action: Callable[[Any], Any]) -> Any:
        """
        Run ``action(connection)`` in a transaction.

        Raises
        ------
        DataDatabaseNotConfigured
            If no host is configured.
        DataDatabaseError
            If the database is offline, or the action or the commit fails.
        """
        try:
            with self.connection() as connection:
                return action(connection)
        except psycopg.Error as exc:
            raise data_error(exc) from exc

    def read(self, uuid: UUID) -> dict[int, ChannelState]:
        """
        Return the state of the rows of a sensor by sid.

        Raises
        ------
        DataDatabaseError
        """
        return self._run(lambda connection: read_rows(connection, uuid))

    def write(self, uuid: UUID, states: Mapping[int, ChannelState | None]) -> dict[int, ChannelState]:
        """
        Write the rows of a sensor, see :func:`write_rows`, and return their state by sid.

        Raises
        ------
        DataDatabaseError
        """

        def action(connection: Any) -> dict[int, ChannelState]:
            write_rows(connection, uuid, states)
            return read_rows(connection, uuid)

        return self._run(action)

    def disable(self, uuid: UUID) -> None:
        """
        Disable all rows of a (deleted) sensor.

        Raises
        ------
        DataDatabaseError
        """
        self._run(lambda connection: write_rows(connection, uuid, {}))

    def with_data(self, uuids: Collection[UUID]) -> set[UUID]:
        """
        Return the sensors, of those given, that have stored data.

        Raises
        ------
        DataDatabaseError
            Also if the user may not read ``sensor_data``.
        """
        if not uuids:
            return set()

        def action(connection: Any) -> set[UUID]:
            # Whether sensor_data can be read is news for the status of the database, see service.datapool
            try:
                rows = connection.execute(WITH_DATA, (list(uuids),)).fetchall()
            except psycopg.errors.InsufficientPrivilege:
                datapool.report_data_read(False)
                raise
            datapool.report_data_read(True)
            return {row[0] for row in rows}

        return self._run(action)
