"""
Backup and restore of the table ``sensors`` of the sensor data database (PostgreSQL), see :mod:`configdb.datadb`.

The backup is a JSON file with all rows and all columns of the table, indented and compressed with gzip like the
backup of the configuration::

    {"format": "kraken-sensors-backup", "version": 1, "created": "2026-01-01T12:00:00Z", "webui_version": "1.0.0",
     "columns": ["id", "label", "enabled", "sensor_sid", "uuid"], "rows": [[1, "Temperature", true, 0, "<uuid>"]]}

A value that JSON does not know is written as text, e.g. a uuid, and read back by PostgreSQL.

A restore never deletes a row, the stored data references them. The rows are matched by their ``id``:

* A row of the backup that differs gets the values of the backup in all columns of the backup.
* A row of the backup that is missing is inserted with its ``id``. The sequence of ``id`` is then moved past the
  inserted ids with ``nextval``, for which ``USAGE`` on the sequence is enough.
* A row that is not in the backup is kept as it is.

Like the restore of the configuration (:mod:`configdb.backup`) it takes two requests with the same file:
:meth:`SensorsBackup.preview` tells what would change, :meth:`SensorsBackup.restore` takes the token of the preview and
writes the changes in one transaction, unless the table changed since.
"""

import json
from collections.abc import Collection
from typing import Any
from uuid import UUID

from psycopg import sql
from pydantic_core import to_jsonable_python

from .backup import BackupFileError, DatabaseChanged, StaleRestore, digest, header, parse_file
from .datadb import DataDatabase

FORMAT = "kraken-sensors-backup"
VERSION = 1
TABLE = sql.Identifier("sensors")
KEY = "id"

READ_TABLE = "SELECT * FROM sensors ORDER BY id"
# The rows are locked until the restore is committed
LOCK_TABLE = f"{READ_TABLE} FOR UPDATE"
SEQUENCE = "SELECT pg_get_serial_sequence('sensors', 'id')"
NEXT_VALUE = "SELECT nextval(%s::regclass)"
# The sensors, of those given, with an enabled row
ENABLED = "SELECT DISTINCT uuid FROM sensors WHERE uuid = ANY(%s) AND enabled"
SKIP_VALUES = "SELECT max(nextval(%s::regclass)) FROM generate_series(1, %s)"


def read_table(connection: Any, statement: str = READ_TABLE) -> tuple[list[str], list[list[Any]]]:
    """Return the names of the columns of the table and its rows, with the values as they are written to a backup."""
    cursor = connection.execute(statement)
    columns = [column.name for column in cursor.description]
    return columns, [to_jsonable_python(list(row), fallback=str) for row in cursor.fetchall()]


def parse(body: bytes) -> dict[str, Any]:
    """
    Parse a backup file.

    Raises
    ------
    BackupFileError
    """
    data = parse_file(body, FORMAT, VERSION)
    columns, rows = data.get("columns"), data.get("rows")
    if (
        not isinstance(columns, list)
        or not all(isinstance(name, str) for name in columns)
        or len(set(columns)) != len(columns)
        or KEY not in columns
    ):
        raise BackupFileError(f"The backup must name its columns, with the column {KEY}.")
    scalar = (str, int, float, bool, type(None))
    if not isinstance(rows, list) or not all(
        isinstance(row, list) and len(row) == len(columns) and all(isinstance(value, scalar) for value in row)
        for row in rows
    ):
        raise BackupFileError("The rows of the backup must be lists with a plain value for every column.")
    ids = [row[columns.index(KEY)] for row in rows]
    if not all(isinstance(value, int) and not isinstance(value, bool) for value in ids) or len(set(ids)) != len(ids):
        raise BackupFileError(f"Every row of the backup needs its own integer {KEY}.")
    return data


class Plan:
    """
    What a restore changes.

    Parameters
    ----------
    body: bytes
        The backup file.
    columns: list[str]
        The columns of the table.
    rows: list[list]
        The rows of the table, see :func:`read_table`.

    Raises
    ------
    BackupFileError
        Also if the backup has a column that the table does not have.
    """

    def __init__(self, body: bytes, columns: list[str], rows: list[list[Any]]) -> None:
        self.backup = parse(body)
        self.columns: list[str] = self.backup["columns"]
        if unknown := [name for name in self.columns if name not in columns]:
            raise BackupFileError(f"The table sensors has no column {', '.join(unknown)}: the backup does not fit.")
        key = self.columns.index(KEY)
        self.new = {row[key]: dict(zip(self.columns, row)) for row in self.backup["rows"]}
        self.old = {row[columns.index(KEY)]: dict(zip(columns, row)) for row in rows}
        self.added = [row_id for row_id in self.new if row_id not in self.old]
        self.changed = [
            row_id
            for row_id, row in self.new.items()
            if row_id in self.old and any(self.old[row_id][name] != value for name, value in row.items())
        ]
        self.token = digest(body, json.dumps([columns, rows]))

    @staticmethod
    def describe(row: dict[str, Any]) -> dict[str, Any]:
        """Return a row as an entry of a preview."""
        label = row.get("label")
        return {"id": str(row[KEY]), "label": label if isinstance(label, str) else ""}

    def counts(self) -> dict[str, int]:
        """Return the number of rows inserted and updated."""
        return {"added": len(self.added), "changed": len(self.changed)}

    def preview(self) -> dict[str, Any]:
        """Return the plan for the page, see :meth:`SensorsBackup.preview`."""

        def changed(row_id: int) -> dict[str, Any]:
            new, old = self.new[row_id], self.old[row_id]
            return self.describe(new) | {"details": ", ".join(name for name in new if new[name] != old[name])}

        section = {
            "title": "Rows",
            "added": [self.describe(self.new[row_id]) for row_id in self.added],
            "changed": [changed(row_id) for row_id in self.changed],
            "removed": [],
            "kept": [self.describe(row) for row_id, row in self.old.items() if row_id not in self.new],
            "unchanged": len(self.new) - len(self.added) - len(self.changed),
        }
        about = {key: self.backup.get(key) for key in ("created", "webui_version")}
        return {"backup": about, "sections": [section], "errors": [], "token": self.token}


class SensorsBackup(DataDatabase):
    """Backup and restore of the table ``sensors``, see the module docstring."""

    def export(self) -> dict[str, Any]:
        """
        Return the backup of the table.

        Raises
        ------
        DataDatabaseError
        """
        columns, rows = self._run(read_table)
        return header(FORMAT, VERSION) | {"columns": columns, "rows": rows}

    def enabled(self, uuids: Collection[UUID]) -> set[UUID]:
        """
        Return the sensors, of those given, that have an enabled row.

        Raises
        ------
        DataDatabaseError
        """
        rows = self._run(lambda connection: connection.execute(ENABLED, (list(uuids),)).fetchall())
        return {row[0] for row in rows}

    def preview(self, body: bytes) -> dict[str, Any]:
        """
        Tell what restoring a backup file would change. Nothing is written.

        Returns
        -------
        dict
            Like :meth:`configdb.backup.ConfigBackup.preview`, with one section: the rows to insert (``added``), to
            update (``changed``) and those that are not in the backup and stay as they are (``kept``).

        Raises
        ------
        BackupFileError
        DataDatabaseError
        """
        return Plan(body, *self._run(read_table)).preview()

    @staticmethod
    def _apply(connection: Any, plan: Plan) -> None:
        """Write the changes of a plan in the transaction of the connection."""
        others = [name for name in plan.columns if name != KEY]
        if plan.changed:
            assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in others)
            update = sql.SQL("UPDATE {} SET {} WHERE {} = %s").format(TABLE, assignments, sql.Identifier(KEY))
            for row_id in plan.changed:
                connection.execute(update.as_string(), (*(plan.new[row_id][name] for name in others), row_id))
        if not plan.added:
            return
        # OVERRIDING SYSTEM VALUE: the id of the backup also if the column is an identity column
        insert = sql.SQL("INSERT INTO {} ({}) OVERRIDING SYSTEM VALUE VALUES ({})").format(
            TABLE,
            sql.SQL(", ").join(sql.Identifier(name) for name in plan.columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in plan.columns),
        )
        for row_id in plan.added:
            connection.execute(insert.as_string(), tuple(plan.new[row_id][name] for name in plan.columns))
        # The sequence does not know the inserted ids: move it past them, so that the next row gets a free id
        (sequence,) = connection.execute(SEQUENCE).fetchone()
        if sequence is not None:
            (value,) = connection.execute(NEXT_VALUE, (sequence,)).fetchone()
            if value < max(plan.added):
                connection.execute(SKIP_VALUES, (sequence, max(plan.added) - value))

    def restore(self, body: bytes, token: str) -> dict[str, int]:
        """
        Write the rows of a backup file to the table, in one transaction.

        Parameters
        ----------
        body: bytes
            The backup file.
        token: str
            The token of the preview of the file.

        Returns
        -------
        dict
            The number of rows ``added`` and ``changed``.

        Raises
        ------
        BackupFileError
        StaleRestore
            If the token is not the one of the preview as it is now. Nothing was changed.
        DataDatabaseError
        """

        def action(connection: Any) -> Plan:
            plan = Plan(body, *read_table(connection, LOCK_TABLE))
            if plan.token != token:
                raise DatabaseChanged()
            self._apply(connection, plan)
            return plan

        try:
            return self._run(action).counts()
        except DatabaseChanged:
            raise StaleRestore(self.preview(body)) from None
