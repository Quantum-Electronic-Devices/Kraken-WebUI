"""
An in-memory fake of the sensor data database: the table ``sensors`` and the statements of :mod:`configdb.datadb`,
:mod:`configdb.data_backup` and :func:`service.connection.check_data_database`. Transactions are emulated like
``with psycopg.connect(...)``. The table has the unique index ``sensors_enabled_label_key ON sensors (label) WHERE
enabled IS TRUE``.
"""

import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg


class LabelViolation(psycopg.errors.UniqueViolation):
    """The error of the unique index of the labels, with the name of the index like the server reports it."""

    diag = SimpleNamespace(constraint_name="sensors_enabled_label_key")  # type: ignore[assignment]


@dataclass
class Row:
    """A row of ``sensors``."""

    id: int
    label: str = ""
    enabled: bool = False
    sensor_sid: int = 0
    uuid: Any = None


COLUMNS = [column.name for column in fields(Row)]
# The columns of an UPDATE or INSERT statement composed with psycopg.sql
QUOTED = re.compile(r'"(\w+)"')


# The types of the columns, as PostgreSQL names them
TYPES = {"id": "integer", "label": "text", "enabled": "boolean", "sensor_sid": "integer", "uuid": "uuid"}
BOOLEANS = {"t": True, "true": True, "f": False, "false": False}
# The characters the text format of COPY escapes
COPY_ESCAPES = str.maketrans({"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"})


def cast(value: Any, type_name: str) -> Any:
    """Return a value given as text as a value of a type, like PostgreSQL casts it."""
    if not isinstance(value, str) or type_name == "text":
        return value
    try:
        if type_name == "integer":
            return int(value)
        if type_name == "boolean":
            return BOOLEANS[value]
        return UUID(value)
    except (ValueError, KeyError):
        message = f'invalid input syntax for type {type_name}: "{value}"\nCONTEXT:  unnamed portal parameter'
        raise psycopg.errors.InvalidTextRepresentation(message) from None


def typed(columns: Iterable[str], values: Iterable[Any]) -> dict[str, Any]:
    """Return the values by column, those given as text as values of the type of the column."""
    return {name: cast(value, TYPES[name]) for name, value in zip(columns, values)}


def copy_text(value: Any) -> str:
    """Return a value in the text format of COPY."""
    if value is None:
        return "\\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    return str(value).translate(COPY_ESCAPES)


class FakeCopy:
    """The cursor of a connection, for ``COPY (SELECT * FROM sensors ORDER BY id) TO STDOUT`` only."""

    def __init__(self, connection: "FakeConnection") -> None:
        self.connection = connection

    def __enter__(self) -> "FakeCopy":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        pass

    def copy(self, statement: str) -> "FakeCopy":
        """Start the copy, itself a context manager."""
        self.connection.execute(statement)
        return self

    def __iter__(self) -> Iterator[memoryview]:
        rows = sorted(self.connection.server.rows, key=lambda row: row.id)
        for row in rows:
            line = "\t".join(copy_text(getattr(row, name)) for name in COLUMNS)
            yield memoryview(f"{line}\n".encode())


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
    measurements: dict[int, int]
        The number of rows of ``sensor_data`` by the id of their row of ``sensors``, which they reference: a row
        with measurements cannot be deleted.
    has_data_table, may_delete, may_delete_data: bool
        Whether there is a table ``sensor_data``, and whether the user may delete rows of ``sensors`` and read and
        delete those of ``sensor_data``.
    sequence: int
        The last value of the sequence of ``id``. Rolled back with the rows, unlike the one of PostgreSQL.
    sequence_name: str or None
        The name of the sequence, None if ``id`` has none.
    database: str
        The name of the database.
    on_statement: callable or None
        Called with every statement before it is run, e.g. to change the rows like another client.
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
    measurements: dict[int, int] = field(default_factory=dict)
    has_data_table: bool = True
    may_delete: bool = True
    may_delete_data: bool = True
    sequence: int = 0
    database: str = "sensors"
    sequence_name: str | None = "public.sensors_id_seq"
    on_statement: Callable[[str], None] | None = None

    def add(self, label: str, enabled: bool, sensor_sid: int, uuid: Any) -> Row:
        """Insert a row with the next value of the sequence as its id."""
        self.sequence += 1
        return self.insert(Row(self.sequence, label, enabled, sensor_sid, uuid))

    def insert(self, row: Row) -> Row:
        """Insert a row with its id, which is the primary key."""
        if any(other.id == row.id for other in self.rows):
            raise psycopg.errors.UniqueViolation("duplicate key value violates unique constraint sensors_pkey")
        self.rows.append(row)
        return row

    def check_labels(self) -> None:
        """The unique index of the labels of the enabled rows (``sensors_enabled_label_key``)."""
        labels = [row.label for row in self.rows if row.enabled]
        for label in labels:
            if labels.count(label) > 1:
                raise psycopg.errors.UniqueViolation(
                    'duplicate key value violates unique constraint "sensors_enabled_label_key"\n'
                    f"DETAIL:  Key (label)=({label}) already exists."
                )

    def delete(self, ids: list[int]) -> None:
        """Delete rows, unless ``sensor_data`` references one of them."""
        if not self.may_delete:
            raise psycopg.errors.InsufficientPrivilege("permission denied for table sensors")
        if any(self.measurements.get(row_id) for row_id in ids):
            raise psycopg.errors.ForeignKeyViolation(
                'update or delete on table "sensors" violates foreign key constraint "sensor_data_sensor_id_fkey"'
            )
        self.rows = [row for row in self.rows if row.id not in ids]

    def delete_data(self, ids: list[int]) -> int:
        """Delete the measurements of rows and return their number."""
        if not self.may_delete_data:
            raise psycopg.errors.InsufficientPrivilege("permission denied for table sensor_data")
        return sum(self.measurements.pop(row_id, 0) for row_id in ids)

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

    def __init__(self, rows: list[tuple[Any, ...]], rowcount: int = 0) -> None:
        self.rows = rows
        self.rowcount = rowcount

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
        self.snapshot: tuple[list[Row], int, dict[int, int]] = ([], 0, {})

    def __enter__(self) -> "FakeConnection":
        server = self.server
        self.snapshot = ([Row(**vars(row)) for row in server.rows], server.sequence, dict(server.measurements))
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.closed = True
        if exc_type is not None:
            self.server.rows, self.server.sequence, self.server.measurements = self.snapshot
        elif self.server.fail_commit:
            self.server.rows, self.server.sequence, self.server.measurements = self.snapshot
            raise psycopg.OperationalError("commit failed")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """A savepoint: the rows are set back if the block fails."""
        snapshot = [Row(**vars(row)) for row in self.server.rows]
        try:
            yield
        except BaseException:
            self.server.rows = snapshot
            raise

    def check_label(self, label: str, enabled: bool, row_id: int | None = None) -> None:
        """The unique index: refuse an enabled row with the label of another enabled row."""
        others = (row for row in self.server.rows if row.enabled and row.id != row_id)
        if enabled and any(row.label == label for row in others):
            raise LabelViolation(f"duplicate key value violates unique constraint: Key (label)=({label})")

    def with_data(self, uuids: list[Any]) -> FakeCursor:
        """The sensors of `uuids` with stored data, unless ``sensor_data`` may not be read."""
        if not self.server.reads_data:
            raise psycopg.errors.InsufficientPrivilege("permission denied for table sensor_data")
        found = {row.uuid for row in self.server.rows if row.uuid in uuids and row.id in self.server.data}
        return FakeCursor([(uuid,) for uuid in found])

    def cursor(self) -> FakeCopy:
        """Return a cursor that copies the table."""
        return FakeCopy(self)

    def backup_statement(self, statement: str, params: tuple[Any, ...]) -> FakeCursor | None:
        """Run a statement of :mod:`configdb.data_backup`, None for another one."""
        # pylint: disable=too-many-return-statements,too-many-branches
        server = self.server
        if statement.startswith("SELECT current_database()"):
            return FakeCursor([(server.database,)])
        if statement.startswith("SELECT attname, format_type"):
            return FakeCursor(list(TYPES.items()))
        if statement.startswith(("COPY (SELECT * FROM sensors ORDER BY id) TO STDOUT", "SELECT id FROM sensors")):
            return FakeCursor([])
        if statement.startswith("SELECT has_table_privilege('sensors', 'DELETE')"):
            return FakeCursor([(server.may_delete, server.has_data_table, server.may_delete_data)])
        if statement.startswith("SELECT sensor_id, count(*) FROM sensor_data"):
            return FakeCursor(
                [(row_id, server.measurements[row_id]) for row_id in params[0] if row_id in server.measurements]
            )
        if statement.startswith("DELETE FROM sensor_data"):
            return FakeCursor([], server.delete_data(params[0]))
        if statement.startswith("DELETE FROM sensors"):
            server.delete(params[0])
            return FakeCursor([])
        if statement.startswith("UPDATE sensors SET enabled = false WHERE id = ANY"):
            for row in server.rows:
                row.enabled = row.enabled and row.id not in params[0]
            return FakeCursor([])
        if statement.startswith('UPDATE "sensors" SET'):
            *columns, _ = QUOTED.findall(statement)[1:]
            *values, row_id = params
            for row in server.rows:
                if row.id == row_id:
                    vars(row).update(typed(columns, values))
            server.check_labels()
            return FakeCursor([])
        if statement.startswith('INSERT INTO "sensors"'):
            server.insert(Row(**typed(QUOTED.findall(statement)[1:], params)))
            server.check_labels()
            return FakeCursor([])
        if statement.startswith("SELECT DISTINCT uuid FROM sensors"):
            return FakeCursor(list({(row.uuid,) for row in server.rows if row.uuid in params[0] and row.enabled}))
        if statement.startswith("SELECT pg_get_serial_sequence"):
            return FakeCursor([(server.sequence_name,)])
        if "nextval" in statement:
            server.sequence += params[1] if len(params) > 1 else 1
            return FakeCursor([(server.sequence,)])
        return None

    def execute(self, statement: str, params: tuple[Any, ...] = ()) -> FakeCursor:
        """Run one of the known statements."""
        # pylint: disable=too-many-return-statements,too-many-branches
        statement = " ".join(statement.split())
        self.server.statements.append(statement)
        if self.server.on_statement:
            self.server.on_statement(statement)
        if self.server.fail_on and statement.startswith(self.server.fail_on):
            raise psycopg.errors.InsufficientPrivilege("permission denied for table sensors")
        rows = self.server.rows
        if (cursor := self.backup_statement(statement, params)) is not None:
            return cursor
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
        if statement.startswith("SELECT uuid, sensor_sid FROM sensors WHERE enabled AND label"):
            (label,) = params
            return FakeCursor([(row.uuid, row.sensor_sid) for row in rows if row.enabled and row.label == label])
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
            self.check_label(label, enabled)
            return FakeCursor([(self.server.add(label, enabled, sid, uuid).id,)])
        if statement.startswith("UPDATE sensors SET label"):
            label, enabled, row_id = params
            self.check_label(label, enabled, row_id)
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
