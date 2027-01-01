"""
The rows of the channels of the sensors in the table ``sensors`` of the sensor data database (PostgreSQL).

A value received from MQTT is stored only if the table ``sensors`` has an enabled row for the uuid and the sid of the
sensor::

    INSERT INTO sensor_data (time, sensor_id, value)
    VALUES ($1, (SELECT id FROM sensors WHERE uuid=$2 and sensor_sid=$3 and enabled), $4)

The channels are the entries of ``channels`` of a sensor of any type, each with its sid. Every channel has a row,
disabled by default. The ``database`` section of a channel (``{"enabled": bool, "label": str}``, see
:class:`configdb.schema.DatabaseConfigModel`) is not stored in the configuration database: it is read from the row when
a sensor is read, and written to the row when the sensor is saved:

* A channel with a section: its row gets the label and is enabled or disabled. A sensor keeps its uuid forever, so an
  existing row is reused: the enabled one, otherwise the newest.
* A channel without a section, e.g. sent by a client that does not know it: its row is kept as it is.
* A channel without a row gets one, disabled and with an empty label unless its section says otherwise.
* The rows of channels the sensor no longer has, and all rows of a deleted sensor, are disabled, not deleted: the
  stored data references them. Only the restore of a backup of the table deletes rows, see
  :mod:`configdb.data_backup`.

A label is unique among the enabled rows, compared as stored: stripped (see the model) and case-sensitive. The database
decides: the unique index :data:`LABEL_INDEX` of its schema refuses a row that would store data with the label of
another enabled row. A sensor is saved in this order (:meth:`DataDatabase.writing`):

0. If the caller tells which state of the rows its sections are based on (:func:`rows_revision`), the rows are locked
   and compared, and each row once more when it is written. If something else changed them, e.g. a script, this is a
   :class:`RowsChanged`: nothing is saved.
1. The rows are written in a transaction. A row that the index refuses is a :class:`DuplicateLabel`: nothing is saved.
2. The configuration database is written. If that fails, the rows are rolled back.
3. The transaction is committed.

If the sensor data database is not configured, cannot be reached or refuses the write for another reason, the
configuration is saved all the same and the rows are left as they are; saving the sensor again later creates the
missing rows. The same holds for a commit that fails after the configuration was written: the configuration is not
undone.

The web interface needs ``SELECT``, ``INSERT`` and ``UPDATE`` on ``sensors`` and ``USAGE`` on the sequence of its
``id``. With ``SELECT`` on ``sensor_data`` it also tells which sensors have stored data (:data:`WITH_DATA`), which the
delete dialog of the configuration editor asks for; ``sensor_data`` needs an index on ``sensor_id`` for that.

Changes of the configuration made outside the web interface (e.g. with mongosh) do not change the rows.
"""

import hashlib
import json
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

import psycopg
from pydantic import BaseModel

from service import datapool
from service.datapool import DataDatabaseError, DataDatabaseNotConfigured, data_error

# The key of the section of a channel in the documents of the API
SECTION = "database"
# The key of the list of channels of a sensor
CHANNELS = "channels"


__all__ = [
    "ChannelState",
    "DataDatabase",
    "DataDatabaseError",
    "DataDatabaseNotConfigured",
    "DuplicateLabel",
    "RowsChanged",
    "document_channels",
    "has_channels",
    "insert_states",
    "requested_states",
    "rows_revision",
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


class DuplicateLabel(DataDatabaseError):
    """
    Channels would store their data with a label that another enabled row has.

    Parameters
    ----------
    conflicts: dict
        By the sid of each refused channel: the uuid and the sid of the row that has its label, None if that row is
        gone again.
    """

    def __init__(self, conflicts: dict[int, tuple[UUID, int] | None]) -> None:
        sids = ", ".join(str(sid) for sid in conflicts)
        super().__init__(f"Another enabled row has the database label of channel {sids}.")
        self.conflicts = conflicts


class RowsChanged(DataDatabaseError):
    """
    The rows of a sensor are not in the state the caller expected.

    Parameters
    ----------
    states: dict
        The current state of the rows by sid.
    """

    def __init__(self, states: dict[int, ChannelState]) -> None:
        super().__init__("The database settings of the sensor were changed by someone else.")
        self.states = states


def has_channels(model: type[BaseModel]) -> bool:
    """Return True for the models of sensors, whose channels have a row in the sensor data database."""
    return CHANNELS in model.model_fields


def document_channels(document: Mapping[str, Any]) -> Iterator[tuple[int, dict[str, Any]]]:
    """
    Yield the sid and the channel of each channel of a document of the API. Entries of ``channels`` that are no objects
    or have no integer sid (only possible in an invalid document) are left out.
    """
    channels = document.get(CHANNELS)
    for channel in channels if isinstance(channels, list) else []:
        sid = channel.get("sid") if isinstance(channel, dict) else None
        if isinstance(sid, int) and not isinstance(sid, bool):
            yield sid, channel


def requested_states(model: BaseModel) -> dict[int, ChannelState | None]:
    """
    Return the sections of the channels of a validated document.

    Returns
    -------
    dict
        By sid: the section, None if the channel has none.
    """

    def state(channel: BaseModel) -> ChannelState | None:
        if SECTION not in channel.model_fields_set:
            return None
        section = getattr(channel, SECTION)
        return ChannelState(section.enabled, section.label)

    return {channel.sid: state(channel) for channel in getattr(model, CHANNELS, [])}


def insert_states(document: dict[str, Any], states: Mapping[int, ChannelState]) -> None:
    """
    Add the ``database`` section to every channel of a document of the API, :data:`DEFAULT_STATE` for channels without
    a row.
    """
    for sid, channel in document_channels(document):
        channel[SECTION] = asdict(states.get(sid, DEFAULT_STATE))


def rows_revision(states: Mapping[int, ChannelState]) -> str:
    """Return the revision of the rows of a sensor, a hash of their state by sid (see :func:`read_rows`)."""
    canonical = json.dumps([(sid, state.label, state.enabled) for sid, state in sorted(states.items())])
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


# The unique index of the schema of the database: ON sensors (label) WHERE enabled IS TRUE
LABEL_INDEX = "sensors_enabled_label_key"

# The enabled row with a label; at most one, see LABEL_INDEX
FIND_LABEL = "SELECT uuid, sensor_sid FROM sensors WHERE enabled AND label = %s"

# The rows of a sensor. Of several rows of a channel the last one counts: the enabled one, otherwise the newest.
READ_ROWS = "SELECT sensor_sid, label, enabled FROM sensors WHERE uuid = %s ORDER BY sensor_sid, enabled, id"

# Keeps the rows of a sensor from being changed until the end of the transaction
LOCK_ROWS = "SELECT id FROM sensors WHERE uuid = %s ORDER BY id FOR UPDATE"

FIND_ROW = """
    SELECT id, label, enabled FROM sensors WHERE uuid = %s AND sensor_sid = %s
    ORDER BY enabled DESC, id DESC LIMIT 1 FOR UPDATE
"""

INSERT_ROW = "INSERT INTO sensors (label, enabled, sensor_sid, uuid) VALUES (%s, %s, %s, %s) RETURNING id"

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


def duplicate_labels(states: Mapping[int, ChannelState | None]) -> dict[int, int]:
    """
    Return the channels of a document that store their data with the same label.

    Returns
    -------
    dict
        By the sid of each such channel: the sid of another channel with its label.
    """
    by_label: dict[str, list[int]] = {}
    for sid, state in states.items():
        if state is not None and state.enabled:
            by_label.setdefault(state.label, []).append(sid)
    return {
        sid: next(other for other in sids if other != sid)
        for sids in by_label.values()
        if len(sids) > 1
        for sid in sids
    }


def write_rows(
    connection: Any,
    uuid: UUID,
    states: Mapping[int, ChannelState | None],
    before: Mapping[int, ChannelState] | None = None,
) -> None:
    """
    Write the rows of a sensor in the current transaction of ``connection``.

    The rows that stop storing data or change their label are disabled first, so that a label can move between the
    channels of the sensor. Each row that stores data is then enabled in a savepoint: every refused channel is found,
    and the transaction can still read which row has its label.

    Parameters
    ----------
    connection: psycopg.Connection
        The connection.
    uuid: UUID
        The id of the configuration document, the uuid of the sensor.
    states: Mapping
        The result of :func:`requested_states`. The rows of the other channels are disabled.
    before: Mapping or None, default=None
        The state the rows must still have when they are written, by sid. Locked rows do not change, but a row can be
        added for a channel that does not store its data. None overwrites any state.

    Raises
    ------
    RowsChanged
        If a row does not have the state `before`. The transaction must be rolled back.
    DuplicateLabel
        If another enabled row has the label of a channel that stores its data. The transaction must be rolled back.
    """
    connection.execute(DISABLE_OTHERS, (uuid, list(states)))
    enabling: list[tuple[str, int, int]] = []
    for sid, state in states.items():
        row = connection.execute(FIND_ROW, (uuid, sid)).fetchone()
        if before is not None and before.get(sid) != (ChannelState(row[2], row[1]) if row else None):
            raise RowsChanged(read_rows(connection, uuid))
        if row is None:
            state = state or DEFAULT_STATE
            row = (*connection.execute(INSERT_ROW, (state.label, False, sid, uuid)).fetchone(), state.label, False)
        if state is None or (row[1], row[2]) == (state.label, state.enabled):
            continue
        connection.execute(DISABLE_CHANNEL, (uuid, sid))  # Including other enabled rows of the channel
        if state.enabled:
            enabling.append((state.label, sid, row[0]))
        elif row[1] != state.label:
            connection.execute(UPDATE_ROW, (state.label, False, row[0]))
    conflicts: dict[int, tuple[UUID, int] | None] = {}
    for label, sid, row_id in sorted(enabling):  # By label: two saves take the labels in the same order
        try:
            with connection.transaction():
                connection.execute(UPDATE_ROW, (label, True, row_id))
        except psycopg.errors.UniqueViolation as exc:
            if exc.diag.constraint_name != LABEL_INDEX:
                if before is None:
                    raise
                # Another enabled row of the channel, added since the row was found above
                raise RowsChanged(read_rows(connection, uuid)) from exc
            conflicts[sid] = connection.execute(FIND_LABEL, (label,)).fetchone()
    if conflicts:
        raise DuplicateLabel(conflicts)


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

    @contextmanager
    def writing(
        self, uuid: UUID, states: Mapping[int, ChannelState | None], expected: str | None = None
    ) -> Iterator[tuple[dict[int, ChannelState], bool]]:
        """
        Write the rows of a sensor, see :func:`write_rows`, and yield their state by sid and whether it changed. The
        rows are committed if the block succeeds and rolled back if it raises: the block writes the configuration. If
        ``expected`` is given and a state is written, the rows must have this revision, see :func:`rows_revision`.

        Raises
        ------
        RowsChanged
            Before the block is run.
        DuplicateLabel
            Before the block is run.
        DataDatabaseError
            Before the block is run, or after it if the commit fails: the block is not undone then.
        """
        try:
            with self.connection() as connection:
                compare = expected is not None and any(state is not None for state in states.values())
                if compare:
                    connection.execute(LOCK_ROWS, (uuid,))
                before = read_rows(connection, uuid)
                if compare and rows_revision(before) != expected:
                    raise RowsChanged(before)
                write_rows(connection, uuid, states, before if compare else None)
                rows = read_rows(connection, uuid)
                yield rows, rows != before
        except psycopg.Error as exc:
            raise data_error(exc) from exc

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
