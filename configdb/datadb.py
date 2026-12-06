"""
Sync the table ``sensors`` of the sensor data database (PostgreSQL) with the configuration database.

A value received from MQTT is stored only if the table ``sensors`` has an enabled row for the uuid and the sid of the
sensor::

    INSERT INTO sensor_data (time, sensor_id, value)
    VALUES ($1, (SELECT id FROM sensors WHERE uuid=$2 and sensor_sid=$3 and enabled), $4)

The configuration of every channel may have a ``database`` section ``{"enabled": bool, "label": str}``, see
:class:`configdb.schema.DatabaseConfigModel`. The channels are the entries of ``config`` of Tinkerforge and LabNode
sensors, keyed by their sid, and the generic sensors themselves (sid 0). When a document is created, changed or
deleted, the rows of its channels are synced:

* "Store data in database" is on: the row of the uuid and sid gets the label and is enabled. A sensor keeps its uuid
  forever, so the row is reused when the data is stored again later: the enabled row, otherwise the newest one. Only a
  channel that never had a row gets a new one.
* "Store data in database" is off, the section or the channel was removed, or the document was deleted: the row is
  disabled. Rows are never deleted, the stored data references them.
* Channels that had no ``database`` section before and have none now are not touched, so rows created by other means
  stay as they are. The sensor data database is not even connected for documents without any section.

The rows are written in a transaction that is committed after the configuration database was written, and rolled back
if that fails. A save therefore fails as a whole if the sensor data database cannot be written. Only if the commit
itself fails after the configuration was written, the two can differ; saving the document again syncs the rows.

The web interface needs ``SELECT``, ``INSERT`` and ``UPDATE`` on ``sensors`` and ``USAGE`` on the sequence of its
``id``. Changes of the configuration made outside the web interface (e.g. with mongosh) are not synced.
"""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from service import effective, postgres


class DataDatabaseError(Exception):
    """
    The sensor data database is not configured, cannot be reached or returned an error.

    :class:`configdb.repository.ConfigRepository` raises it as :class:`configdb.repository.DataDatabaseUnavailable`.
    """


@dataclass(frozen=True)
class ChannelState:
    """
    The ``database`` section of a channel.

    Parameters
    ----------
    enabled: bool
        Whether the data is stored.
    label: str
        The label of the row.
    """

    enabled: bool
    label: str


def database_sections(document: Mapping[str, Any] | None) -> dict[int, ChannelState]:
    """
    Return the ``database`` sections of the channels of a document.

    Parameters
    ----------
    document: Mapping or None
        The document as stored (with ``config`` for Tinkerforge and LabNode sensors) or None if there is none.

    Returns
    -------
    dict
        The sections by sid. Channels without a section and sids that are not integers are left out.
    """
    if document is None:
        return {}
    sections: dict[int, Any] = {}
    if isinstance(document.get("database"), Mapping):
        sections[0] = document["database"]
    config = document.get("config")
    if isinstance(config, Mapping):
        for sid, channel in config.items():
            if isinstance(channel, Mapping) and isinstance(channel.get("database"), Mapping):
                try:
                    sections[int(sid)] = channel["database"]
                except ValueError:
                    continue
    return {
        sid: ChannelState(bool(section.get("enabled", False)), str(section.get("label") or ""))
        for sid, section in sections.items()
    }


def plan_changes(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> dict[int, ChannelState | None]:
    """
    Return the rows to sync after a document changed from ``before`` to ``after``.

    Parameters
    ----------
    before, after: Mapping or None
        The document before and after the change, None if it did not exist.

    Returns
    -------
    dict
        By sid: the state of the row, or None to disable it. Every channel with a section before or after is
        included, so saving a document again repairs its rows.
    """
    old, new = database_sections(before), database_sections(after)
    return {sid: new.get(sid) for sid in sorted(old.keys() | new.keys())}


FIND_ROW = """
    SELECT id, label, enabled FROM sensors WHERE uuid = %s AND sensor_sid = %s
    ORDER BY enabled DESC, id DESC LIMIT 1 FOR UPDATE
"""


def apply_changes(connection: Any, uuid: UUID, changes: Mapping[int, ChannelState | None]) -> None:
    """
    Write the rows of a sensor in the current transaction of ``connection``.

    Parameters
    ----------
    connection: psycopg.Connection
        The connection.
    uuid: UUID
        The id of the configuration document, the uuid of the sensor.
    changes: Mapping
        The result of :func:`plan_changes`.
    """
    for sid, state in changes.items():
        if state is None or not state.enabled:
            connection.execute(
                "UPDATE sensors SET enabled = false WHERE uuid = %s AND sensor_sid = %s AND enabled", (uuid, sid)
            )
            continue
        row = connection.execute(FIND_ROW, (uuid, sid)).fetchone()
        if row is None:
            connection.execute(
                "INSERT INTO sensors (label, enabled, sensor_sid, uuid) VALUES (%s, true, %s, %s)",
                (state.label, sid, uuid),
            )
        elif (row[1], row[2]) != (state.label, True):
            connection.execute("UPDATE sensors SET label = %s, enabled = true WHERE id = %s", (state.label, row[0]))


def _error(exc: Exception) -> DataDatabaseError:
    """Wrap an exception, hiding the password of a URL in its message."""
    return DataDatabaseError(postgres.redact(f"{type(exc).__name__}: {exc}"))


class DataDatabase:
    """
    The sensor data database, connected with the effective settings for every sync.

    Parameters
    ----------
    connection_factory: callable or None, default=None
        Opens the connections, see :func:`service.postgres.connect`.
    """

    def __init__(self, connection_factory: Callable[..., Any] | None = None) -> None:
        self.connection_factory = connection_factory

    @contextmanager
    def sync(self, uuid: UUID, before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> Iterator[None]:
        """
        Sync the rows of a sensor around the write of its configuration.

        The rows are written on entering. The transaction is committed when the block exits without an exception, and
        rolled back otherwise. Without any ``database`` section in ``before`` or ``after``, nothing is done.

        Parameters
        ----------
        uuid: UUID
            The id of the document.
        before, after: Mapping or None
            The document before and after the write, None if it does not exist.

        Raises
        ------
        DataDatabaseError
            If no host is configured, or the database cannot be connected or written.
        """
        changes = plan_changes(before, after)
        if not changes:
            yield
            return
        config = effective.data_database_settings()
        if not config["host"]:
            raise DataDatabaseError("No host of the sensor data database is configured on the settings page.")
        try:
            connection = postgres.connect(config, self.connection_factory)
        except (psycopg.Error, ValueError) as exc:
            raise _error(exc) from exc
        # The connection context commits if the block succeeds, rolls back on an exception, and closes the connection.
        try:
            with connection:
                try:
                    apply_changes(connection, uuid, changes)
                except psycopg.Error as exc:
                    raise _error(exc) from exc
                yield
        except psycopg.Error as exc:  # The commit failed
            raise _error(exc) from exc
