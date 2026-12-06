"""
An in-memory fake of the sensor data database for the statements of :func:`service.connection.check_data_database`.
Connections are context managers that close themselves, like ``with psycopg.connect(...)``.
"""

from dataclasses import dataclass, field
from typing import Any

import psycopg


@dataclass
class FakeServer:
    """
    The fake database server. ``connect`` is the connection factory, see :func:`service.postgres.connect`.

    Parameters
    ----------
    down: bool
        Connections fail.
    has_table, privileged: bool
        The results of the checks of the connection test.
    """

    connections: list["FakeConnection"] = field(default_factory=list)
    statements: list[str] = field(default_factory=list)
    down: bool = False
    has_table: bool = True
    privileged: bool = True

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


class FakeConnection:
    """A connection. As a context manager it closes itself, like psycopg."""

    def __init__(self, server: FakeServer, options: dict[str, Any]) -> None:
        self.server = server
        self.options = options
        self.closed = False

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.closed = True

    def execute(self, statement: str, params: tuple[Any, ...] = ()) -> FakeCursor:  # pylint: disable=unused-argument
        """Run one of the known statements."""
        statement = " ".join(statement.split())
        self.server.statements.append(statement)
        if statement.startswith("SELECT to_regclass"):
            return FakeCursor([(self.server.has_table,)])
        if statement.startswith("SELECT version()"):
            return FakeCursor([("PostgreSQL 16.4 on x86_64-pc-linux-gnu", self.server.privileged)])
        raise AssertionError(f"Unexpected statement: {statement}")
