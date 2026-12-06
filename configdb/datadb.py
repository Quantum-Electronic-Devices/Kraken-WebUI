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
``id``. Changes of the configuration made outside the web interface (e.g. with mongosh) do not change the rows.
"""

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

import psycopg
from pydantic import BaseModel

from service import effective, postgres

# The key of the section of a channel in the documents of the API
SECTION = "database"


class DataDatabaseError(Exception):
    """The sensor data database cannot be reached or returned an error. The message says why."""


class DataDatabaseNotConfigured(DataDatabaseError):
    """No host of the sensor data database is configured."""

    def __init__(self) -> None:
        super().__init__("No host of the sensor data database is configured on the settings page.")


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


def _error(exc: Exception) -> DataDatabaseError:
    """Wrap an exception, shortening a failed connection and hiding the password of a URL in its message."""
    return DataDatabaseError(postgres.redact(postgres.short_error(exc)))


class DataDatabase:
    """
    The rows of the sensors in the sensor data database, connected with the effective settings for every access.

    Parameters
    ----------
    connection_factory: callable or None, default=None
        Opens the connections, see :func:`service.postgres.connect`.
    """

    def __init__(self, connection_factory: Callable[..., Any] | None = None) -> None:
        self.connection_factory = connection_factory

    def _run(self, action: Callable[[Any], Any]) -> Any:
        """
        Run ``action(connection)`` in a transaction, which is committed if it succeeds and rolled back otherwise.

        Raises
        ------
        DataDatabaseNotConfigured
            If no host is configured.
        DataDatabaseError
            If the database cannot be connected or the action or the commit fails.
        """
        config = effective.data_database_settings()
        if not config["host"]:
            raise DataDatabaseNotConfigured()
        try:
            connection = postgres.connect(config, self.connection_factory)
            # The connection context commits if the block succeeds, rolls back on an exception, and closes it.
            with connection:
                return action(connection)
        except (psycopg.Error, ValueError) as exc:
            raise _error(exc) from exc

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
