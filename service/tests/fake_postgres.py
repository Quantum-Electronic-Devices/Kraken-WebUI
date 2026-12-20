"""
An in-memory fake of the sensor data database: the table ``sensors`` and the statements of :mod:`configdb.datadb`
and :func:`service.connection.check_data_database`. Transactions are emulated like ``with psycopg.connect(...)``.
"""

from dataclasses import dataclass, field
from typing import Any

import psycopg


@dataclass
class Row:
    """A row of ``sensors``."""

    id: int
    label: str
    enabled: bool
    sensor_sid: int
    uuid: Any


@dataclass
class FakeServer:  # pylint: disable=too-many-instance-attributes
    """
    The fake database server. ``connect`` is the connection factory, see :func:`service.postgres.connect`.

    Parameters
    ----------
    down: bool
        Connections fail.
    fail_on: str or None
        Statements starting with this text fail.
    fail_commit: bool
        The commit fails.
    has_table, privileged, reads_data: bool
        The results of the checks of the connection test.
    data: set[int]
        The ids of the rows with stored data (the table ``sensor_data``).
    """

    rows: list[Row] = field(default_factory=list)
    connections: list["FakeConnection"] = field(default_factory=list)
    statements: list[str] = field(default_factory=list)
    down: bool = False
    fail_on: str | None = None
    fail_commit: bool = False
    has_table: bool = True
    privileged: bool = True
    reads_data: bool = True
    data: set[int] = field(default_factory=set)

    def add(self, label: str, enabled: bool, sensor_sid: int, uuid: Any) -> Row:
        """Insert a row, like the serial id."""
        row = Row(max((row.id for row in self.rows), default=0) + 1, label, enabled, sensor_sid, uuid)
        self.rows.append(row)
        return row

    def table(self) -> list[tuple[int, str, bool, int]]:
        """Return the rows as (id, label, enabled, sid)."""
        return [(row.id, row.label, row.enabled, row.sensor_sid) for row in self.rows]

    def connect(self, **options: Any) -> "FakeConnection":
        """Open a connection."""
        if self.down:
            raise psycopg.OperationalError("connection refused")
        connection = FakeConnection(self, options)
        self.connections.append(connection)
        return connection


class FakeCursor:
    """The result of a statement."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        """Return the first row or None."""
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        """Return all rows."""
        return self.rows


class FakeConnection:
    """A connection. As a context manager it commits or rolls back, then closes, like psycopg."""

    def __init__(self, server: FakeServer, options: dict[str, Any]) -> None:
        self.server = server
        self.options = options
        self.closed = False
        self.snapshot: list[Row] = []

    def __enter__(self) -> "FakeConnection":
        self.snapshot = [Row(**vars(row)) for row in self.server.rows]
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.closed = True
        if exc_type is not None:
            self.server.rows = self.snapshot
        elif self.server.fail_commit:
            self.server.rows = self.snapshot
            raise psycopg.OperationalError("commit failed")

    def with_data(self, uuids: list[Any]) -> FakeCursor:
        """The sensors of `uuids` with stored data, unless ``sensor_data`` may not be read."""
        if not self.server.reads_data:
            raise psycopg.errors.InsufficientPrivilege("permission denied for table sensor_data")
        found = {row.uuid for row in self.server.rows if row.uuid in uuids and row.id in self.server.data}
        return FakeCursor([(uuid,) for uuid in found])

    def execute(self, statement: str, params: tuple[Any, ...] = ()) -> FakeCursor:
        """Run one of the known statements."""
        # pylint: disable=too-many-return-statements,too-many-branches
        statement = " ".join(statement.split())
        self.server.statements.append(statement)
        if self.server.fail_on and statement.startswith(self.server.fail_on):
            raise psycopg.errors.InsufficientPrivilege("permission denied for table sensors")
        rows = self.server.rows
        if statement.startswith("SELECT to_regclass"):
            return FakeCursor([(self.server.has_table,)])
        if statement.startswith("SELECT version()"):
            return FakeCursor(
                [("PostgreSQL 16.4 on x86_64-pc-linux-gnu", self.server.privileged, self.server.reads_data)]
            )
        if statement.startswith("SELECT DISTINCT s.uuid FROM sensors"):
            return self.with_data(*params)
        if statement.startswith("SELECT sensor_sid, label, enabled FROM sensors"):
            (uuid,) = params
            matches = sorted(
                (row for row in rows if row.uuid == uuid), key=lambda row: (row.sensor_sid, row.enabled, row.id)
            )
            return FakeCursor([(row.sensor_sid, row.label, row.enabled) for row in matches])
        if statement.startswith("SELECT id, label, enabled FROM sensors"):
            uuid, sid = params
            matches = sorted(
                (row for row in rows if row.uuid == uuid and row.sensor_sid == sid),
                key=lambda row: (row.enabled, row.id),
                reverse=True,
            )
            return FakeCursor([(row.id, row.label, row.enabled) for row in matches[:1]])
        if statement.startswith("INSERT INTO sensors"):
            label, enabled, sid, uuid = params
            self.server.add(label, enabled, sid, uuid)
            return FakeCursor([])
        if statement.startswith("UPDATE sensors SET label"):
            label, enabled, row_id = params
            for row in rows:
                if row.id == row_id:
                    row.label, row.enabled = label, enabled
            return FakeCursor([])
        if statement.startswith("UPDATE sensors SET enabled = false"):
            uuid, sids = params
            others = "NOT" in statement
            for row in rows:
                if (
                    row.uuid == uuid
                    and row.enabled
                    and ((row.sensor_sid not in sids) if others else row.sensor_sid == sids)
                ):
                    row.enabled = False
            return FakeCursor([])
        raise AssertionError(f"Unexpected statement: {statement}")
