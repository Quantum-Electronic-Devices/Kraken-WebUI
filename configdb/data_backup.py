"""
Backup and restore of the table ``sensors`` of the sensor data database (PostgreSQL), see :mod:`configdb.datadb`.

The backup is an SQL script compressed with gzip (``.sql.gz``), which the owner of the table restores with ``psql``,
without the web interface::

    gunzip -c kraken-sensors-<time>.sql.gz | psql -v ON_ERROR_STOP=1 -d sensors

The script names this command, with the name of its file and of the database, in the comments at its start. It (see
:func:`render`) holds all rows and all columns of the table as the data of a ``COPY``, in the text
format of PostgreSQL and as the server wrote it. It loads them into a temporary table and writes them to ``sensors``
in one transaction.

A restore never deletes a row, the stored data references them. The rows are matched by their ``id``:

* A row of the backup that differs gets the values of the backup in all columns of the backup.
* A row of the backup that is missing is inserted with its ``id``, and the sequence of ``id`` is moved past the
  inserted ids. The script sets it (``setval``), which the owner may. The web interface calls ``nextval``, for which
  ``USAGE`` on the sequence is enough.
* A row that is not in the backup is kept as it is.

The last line of the script is a comment with its signature, ``-- signature: <hex>``: the signature of everything
before that line, see :func:`configdb.backup.sign`. The web interface restores only scripts with its own signature.
``psql`` does not look at it.

The web interface never runs an uploaded script. :func:`parse` takes the time, the version, the columns and the data
of the ``COPY`` out of it, and accepts it only if the script made of them is the uploaded one, byte for byte. The rows
are then written with the statements of this module. Like the restore of the configuration (:mod:`configdb.backup`) it
takes two requests with the same file: :meth:`SensorsBackup.preview` tells what would change,
:meth:`SensorsBackup.restore` takes the token of the preview and writes the changes in one transaction, unless the
table changed since.
"""

import re
from collections.abc import Collection
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql

from core.version import app_version

from .backup import BackupFileError, DatabaseChanged, StaleRestore, digest, filename, sign, timestamp, verify
from .datadb import DataDatabase

FORMAT = "kraken-sensors-backup"
# The name of a backup file starts with it
FILE_PREFIX = "kraken-sensors"
FILE_SUFFIX = ".sql.gz"
VERSION = 2
TABLE = sql.Identifier("sensors")
KEY = "id"
# The temporary table of the script
STAGE = "kraken_sensors_backup"

# The columns of the table and their types, in the order of the table
COLUMNS = """
    SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute
    WHERE attrelid = 'sensors'::regclass AND attnum > 0 AND NOT attisdropped ORDER BY attnum
"""
DATABASE = "SELECT current_database()"
# A name of a database the script can name in a command
DATABASE_NAME = re.compile(r"[A-Za-z0-9_-]{1,63}")
# The rows as the server writes them, see decode_rows()
COPY_ROWS = "COPY (SELECT * FROM sensors ORDER BY id) TO STDOUT"
# The rows are locked until the restore is committed
LOCK_ROWS = "SELECT id FROM sensors ORDER BY id FOR UPDATE"
SEQUENCE = "SELECT pg_get_serial_sequence('sensors', 'id')"
NEXT_VALUE = "SELECT nextval(%s::regclass)"
SKIP_VALUES = "SELECT max(nextval(%s::regclass)) FROM generate_series(1, %s)"
# The sensors, of those given, with an enabled row
ENABLED = "SELECT DISTINCT uuid FROM sensors WHERE uuid = ANY(%s) AND enabled"

# A column the script can name without quoting games
COLUMN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# What a script says about itself in its first lines
HEAD = re.compile(
    rb"-- kraken-sensors-backup, version (?P<version>\d{1,4})\n"
    rb"-- created: (?P<created>[0-9TZ:-]{1,30})\n"
    rb"-- web interface: (?P<webui_version>[A-Za-z0-9.+_-]{1,100})\n"
    rb"-- database: (?P<database>[A-Za-z0-9_-]{1,63})\n"
    rb"-- columns: (?P<columns>[A-Za-z0-9_, ]+)\n"
)
# The data of the COPY of a script is between these lines
DATA_START = b" FROM stdin;\n"
DATA_END = b"\\.\n"
# The last line of a script: the signature of all before it, in hex
SIGNATURE_LINE = re.compile(rb"-- signature: ([0-9a-f]{1,200})\n")
# The escapes of the text format of COPY that the server writes
ESCAPES = {"\\": "\\", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
ESCAPE = re.compile(r"\\(.?)")
NULL = "\\N"

Rows = dict[int, dict[str, str | None]]


def quoted(names: Collection[str], prefix: str = "") -> str:
    """Return the names of columns as a list for a statement, each quoted and after `prefix`."""
    return ", ".join(f'{prefix}"{name}"' for name in names)


def render(created: str, webui_version: str, database: str, columns: list[str], data: bytes) -> bytes:
    """
    Return the script of a backup.

    Parameters
    ----------
    created: str
        When the backup was made, see :func:`configdb.backup.timestamp`.
    webui_version: str
        The version of the web interface that made it.
    database: str
        The name of the database of the table, for the command that restores the backup.
    columns: list[str]
        The columns of the table, :data:`KEY` among them.
    data: bytes
        The rows in the text format of ``COPY``, each with its line break.
    """
    others = [name for name in columns if name != KEY]
    update = "NOTHING"
    if others:
        assignments = ", ".join(f'"{name}" = EXCLUDED."{name}"' for name in others)
        update = (
            f"UPDATE SET {assignments}\n"
            f"    WHERE ({quoted(others, 'sensors.')}) IS DISTINCT FROM ({quoted(others, 'EXCLUDED.')})"
        )
    head = f"""-- {FORMAT}, version {VERSION}
-- created: {created}
-- web interface: {webui_version}
-- database: {database}
-- columns: {", ".join(columns)}
--
-- All rows of the table sensors. Restore them with psql, as the owner of the table:
--
--     gunzip -c {filename(FILE_PREFIX, created, FILE_SUFFIX)} | psql -v ON_ERROR_STOP=1 -d {database}
--
-- Rows are updated or inserted by their id, and no row is deleted. The sequence of the id is moved
-- past the ids of the table. Another server or user: add -h <host> -p <port> -U <user> to psql.

BEGIN;
CREATE TEMP TABLE {STAGE} (LIKE sensors INCLUDING DEFAULTS) ON COMMIT DROP;
COPY {STAGE} ({quoted(columns)}) FROM stdin;
"""
    tail = f"""\\.
INSERT INTO sensors ({quoted(columns)}) OVERRIDING SYSTEM VALUE
    SELECT {quoted(columns)} FROM {STAGE}
    ON CONFLICT ("{KEY}") DO {update};
-- The next new row gets an id after those of the table
SELECT setval(seq, GREATEST((SELECT max("{KEY}") FROM sensors), nextval(seq)))
    FROM (SELECT pg_get_serial_sequence('sensors', '{KEY}')::regclass AS seq) AS sequence
    WHERE seq IS NOT NULL AND EXISTS (SELECT FROM sensors);
COMMIT;
"""
    return head.encode() + data + tail.encode()


def signed(script: bytes) -> bytes:
    """Return a script with its signature as the last line."""
    return script + f"-- signature: {sign(script)}\n".encode()


def verified(body: bytes) -> bytes:
    """
    Return the script of a backup file without the line of its signature.

    Raises
    ------
    BackupFileError
        If the last line is no signature, or not the one of the script.
    """
    start = body.rfind(b"\n", 0, -1) + 1
    match = SIGNATURE_LINE.fullmatch(body, start)
    if match is None:
        raise BackupFileError("The file is not signed by this web interface: its last line is no signature.")
    verify(body[:start], match[1].decode())
    return body[:start]


def decode_field(field: str) -> str | None:
    """
    Return a value of the text format of ``COPY``: None for ``\\N``, else the text without its escapes.

    Raises
    ------
    ValueError
        If the field has an escape that the server does not write.
    """
    if field == NULL:
        return None

    def unescape(match: re.Match[str]) -> str:
        return ESCAPES[match[1]]

    try:
        return ESCAPE.sub(unescape, field)
    except KeyError:
        raise ValueError(f"unknown escape in {field!r}") from None


def decode_rows(data: bytes, columns: list[str]) -> Rows:
    """
    Return the rows of the data of a ``COPY`` in the text format by their id: the values by column, as text or None.

    Raises
    ------
    BackupFileError
        If a row does not fit the columns, has no integer id or the id of another row, or cannot be decoded.
    """
    rows: Rows = {}
    try:
        for line in data.decode().split("\n")[:-1]:
            fields = [decode_field(field) for field in line.split("\t")]
            if len(fields) != len(columns):
                raise ValueError(f"{len(fields)} values for {len(columns)} columns")
            row = dict(zip(columns, fields))
            row_id = int(row[KEY] or "")
            if row_id in rows or str(row_id) != row[KEY]:
                raise ValueError(f"the id {row[KEY]!r} is no integer of its own")
            rows[row_id] = row
    except ValueError as exc:
        raise BackupFileError(f"The rows of the backup cannot be read: {exc}.") from None
    return rows


def parse(body: bytes) -> dict[str, Any]:
    """
    Check the signature of a backup file and parse its script, without running anything of it.

    Returns
    -------
    dict
        ``{"created", "webui_version", "columns", "rows"}``, the rows as of :func:`decode_rows`.

    Raises
    ------
    BackupFileError
        If the body is not signed, or not exactly a script as :func:`render` writes it.
    """
    body = verified(body)
    match = HEAD.match(body)
    start = body.find(DATA_START)
    if match is None or start < 0:
        raise BackupFileError(f"The file is no backup of this kind (format {FORMAT}).")
    start += len(DATA_START)
    # The end of the data is the first line that is DATA_END: the server escapes a backslash in the data
    end = start if body.startswith(DATA_END, start) else body.find(b"\n" + DATA_END, start) + 1
    data = body[start:end]
    if int(match["version"]) != VERSION:
        raise BackupFileError(
            f"The backup has version {int(match['version'])} of the format, this web interface reads version {VERSION}."
        )
    created, webui_version = match["created"].decode(), match["webui_version"].decode()
    database = match["database"].decode()
    columns = match["columns"].decode().split(", ")
    if len(set(columns)) != len(columns) or KEY not in columns or not all(map(COLUMN_NAME.fullmatch, columns)):
        raise BackupFileError(f"The backup must name its columns, with the column {KEY}.")
    if render(created, webui_version, database, columns, data) != body:
        raise BackupFileError(
            "The file is not a backup as the web interface makes it: its statements were changed. The web interface "
            "does not run them. Restore the file with psql if it is to be run as it is."
        )
    return {
        "created": created,
        "webui_version": webui_version,
        "columns": columns,
        "rows": decode_rows(data, columns),
    }


def copy_rows(connection: Any) -> bytes:
    """Return all rows of the table in the text format of ``COPY``, as the server writes them."""
    with connection.cursor() as cursor, cursor.copy(COPY_ROWS) as copy:
        return b"".join(bytes(chunk) for chunk in copy)


def read_backup(connection: Any) -> tuple[str, dict[str, str], bytes]:
    """Return the name of the database and :func:`read_table`."""
    (database,) = connection.execute(DATABASE).fetchone()
    return database, *read_table(connection)


def read_table(connection: Any) -> tuple[dict[str, str], bytes]:
    """Return the types of the columns of the table by their name, in the order of the table, and its rows."""
    columns = dict(connection.execute(COLUMNS).fetchall())
    return columns, copy_rows(connection)


class Plan:  # pylint: disable=too-many-instance-attributes  # A plain record
    """
    What a restore changes.

    Parameters
    ----------
    body: bytes
        The backup file.
    types: dict[str, str]
        The types of the columns of the table by their name.
    data: bytes
        The rows of the table, see :func:`copy_rows`.

    Raises
    ------
    BackupFileError
        Also if the backup has a column that the table does not have.
    """

    def __init__(self, body: bytes, types: dict[str, str], data: bytes) -> None:
        self.backup = parse(body)
        self.columns: list[str] = self.backup["columns"]
        if unknown := [name for name in self.columns if name not in types]:
            raise BackupFileError(f"The table sensors has no column {', '.join(unknown)}: the backup does not fit.")
        self.types = types
        self.new: Rows = self.backup["rows"]
        self.old = decode_rows(data, list(types))
        self.added = [row_id for row_id in self.new if row_id not in self.old]
        self.changed = [
            row_id
            for row_id, row in self.new.items()
            if row_id in self.old and any(self.old[row_id][name] != value for name, value in row.items())
        ]
        self.token = digest(body, "\n".join(types), data)

    @staticmethod
    def describe(row: dict[str, str | None]) -> dict[str, Any]:
        """Return a row as an entry of a preview."""
        return {"id": row[KEY], "label": row.get("label") or ""}

    def counts(self) -> dict[str, int]:
        """Return the number of rows inserted and updated."""
        return {"added": len(self.added), "changed": len(self.changed)}

    def check_values(self, connection: Any) -> None:
        """
        Let the server read the values of the rows to write as the types of their columns, without writing them.

        Raises
        ------
        BackupFileError
            If a value is none of its column. The error names the row.
        """
        # The types are those the server names for the columns
        statement = "SELECT " + ", ".join(f"CAST(%s AS {self.types[name]})" for name in self.columns)
        for row_id in (*self.added, *self.changed):
            try:
                connection.execute(statement, tuple(self.new[row_id][name] for name in self.columns))
            except psycopg.DataError as exc:
                reason = str(exc).splitlines()[0]
                raise BackupFileError(f"The row {row_id} of the backup does not fit the table: {reason}.") from None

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
        about = {key: self.backup[key] for key in ("created", "webui_version")}
        return {"backup": about, "sections": [section], "errors": [], "token": self.token}


class SensorsBackup(DataDatabase):
    """Backup and restore of the table ``sensors``, see the module docstring."""

    def export(self) -> tuple[str, bytes]:
        """
        Make the backup of the table.

        Returns
        -------
        tuple
            When the backup was made (see :func:`configdb.backup.timestamp`) and the signed script, not compressed.

        Raises
        ------
        BackupFileError
            If the table has a column, or the database a name, that the script cannot hold.
        DataDatabaseError
        """
        database, types, data = self._run(read_backup)
        if unsupported := [name for name in types if not COLUMN_NAME.fullmatch(name)]:
            raise BackupFileError(f"No backup was made: the name of the column {unsupported[0]!r} is not supported.")
        if not DATABASE_NAME.fullmatch(database):
            raise BackupFileError(f"No backup was made: the name of the database {database!r} is not supported.")
        created = timestamp()
        return created, signed(render(created, app_version(), database, list(types), data))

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
        parse(body)  # A file that is no backup is refused without asking the database

        def action(connection: Any) -> Plan:
            plan = Plan(body, *read_table(connection))
            plan.check_values(connection)
            return plan

        return self._run(action).preview()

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
            connection.execute(LOCK_ROWS)
            plan = Plan(body, *read_table(connection))
            if plan.token != token:
                raise DatabaseChanged()
            self._apply(connection, plan)
            return plan

        try:
            return self._run(action).counts()
        except DatabaseChanged:
            raise StaleRestore(self.preview(body)) from None
