"""
Backup and restore of the table ``sensors`` of the sensor data database (PostgreSQL), see :mod:`configdb.datadb`.

The backup is an SQL script compressed with gzip (``.sql.gz``), which the owner of the table restores with ``psql``,
without the web interface::

    gunzip -c kraken-sensors-<time>.sql.gz | psql -v ON_ERROR_STOP=1 -d sensors

The script (see :func:`render`) names this command, with the name of its file and of the database, in the comments at
its start. It holds all rows and all columns of the table as the data of a ``COPY``, in the text format of PostgreSQL
and as the server wrote it. It loads them into a temporary table and writes them to ``sensors`` in one transaction.

A restore is a clean restore: afterwards the table has exactly the rows of the backup.

* A row that is not in the backup is deleted, with its measurements in the table ``sensor_data``.
* A row of the backup that differs gets the values of the backup in all columns of the backup.
* A row of the backup that is missing is inserted with its ``id``, and the sequence of ``id`` is moved past the
  inserted ids. The script sets it (``setval``), which the owner may. The web interface calls ``nextval``, for which
  ``USAGE`` on the sequence is enough.

The table may have unique indexes on its enabled rows, e.g. of their labels. A row is therefore written disabled and
enabled at the end, when no other row has its old values any more: rows may exchange their labels.

The web interface needs ``DELETE`` on ``sensors``, and ``SELECT`` and ``DELETE`` on ``sensor_data``, only for a
restore that deletes rows; without them such a restore is refused (:class:`MissingPrivileges`).

The last line of the script is a comment with its signature, ``-- signature: <hex>``: the signature of everything
before that line, see :func:`configdb.backup.sign`. The web interface restores only scripts with its own signature.
``psql`` does not look at it.

The web interface never runs an uploaded script. :func:`parse` takes the time, the version, the columns and the data
of the ``COPY`` out of it, and accepts it only if the script made of them is the uploaded one, byte for byte. The rows
are then written with the statements of this module. Like the restore of the configuration (:mod:`configdb.backup`) it
takes two requests with the same file: :meth:`SensorsBackup.preview` tells what would change and how many measurements
would be deleted, :meth:`SensorsBackup.restore` takes the token of the preview and writes the changes in one
transaction, unless the rows of the table changed since.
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
# A changed script gets a new version, and must stay backward compatible: the backups of this version must still be
# restorable. parse() compares a file with the script of render(), so it needs the old script as well.
VERSION = 3
TABLE = sql.Identifier("sensors")
KEY = "id"
# The column that says whether the data of a row is stored. Unique indexes of the table are on the enabled rows.
ENABLED_COLUMN = "enabled"
FALSE = "f"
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
# Whether the user may delete rows, whether there is a table with measurements, and may read and delete them
ACCESS = """
    SELECT has_table_privilege('sensors', 'DELETE'), to_regclass('sensor_data') IS NOT NULL,
        COALESCE(has_table_privilege(to_regclass('sensor_data'), 'SELECT'), false)
        AND COALESCE(has_table_privilege(to_regclass('sensor_data'), 'DELETE'), false)
"""
COUNT_DATA = "SELECT sensor_id, count(*) FROM sensor_data WHERE sensor_id = ANY(%s) GROUP BY sensor_id"
DELETE_DATA = "DELETE FROM sensor_data WHERE sensor_id = ANY(%s)"
DELETE_ROWS = "DELETE FROM sensors WHERE id = ANY(%s)"
# Changed rows are disabled before they are written. In a dry run, so are the rows that a restore deletes.
DISABLE_ROWS = "UPDATE sensors SET enabled = false WHERE id = ANY(%s)"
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
    # Written disabled first and enabled at the end: a unique index on the enabled rows, e.g. of their labels, is then
    # never met by a row that still has its old values
    staged = ENABLED_COLUMN in columns
    others = [name for name in columns if name not in (KEY, ENABLED_COLUMN)]
    selected = ", ".join("false" if name == ENABLED_COLUMN else f'"{name}"' for name in columns)
    update = "NOTHING"
    if others:
        assignments = ", ".join(f'"{name}" = EXCLUDED."{name}"' for name in others)
        update = (
            f"UPDATE SET {assignments}\n"
            f"    WHERE ({quoted(others, 'sensors.')}) IS DISTINCT FROM ({quoted(others, 'EXCLUDED.')})"
        )
    disable = enable = ""
    if staged:
        compared = [name for name in columns if name != KEY]
        disable = f"""UPDATE sensors SET "{ENABLED_COLUMN}" = false FROM {STAGE}
    WHERE sensors."{KEY}" = {STAGE}."{KEY}" AND sensors."{ENABLED_COLUMN}"
    AND ({quoted(compared, 'sensors.')}) IS DISTINCT FROM ({quoted(compared, f'{STAGE}.')});
"""
        enable = f"""UPDATE sensors SET "{ENABLED_COLUMN}" = {STAGE}."{ENABLED_COLUMN}" FROM {STAGE}
    WHERE sensors."{KEY}" = {STAGE}."{KEY}"
    AND sensors."{ENABLED_COLUMN}" IS DISTINCT FROM {STAGE}."{ENABLED_COLUMN}";
"""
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
-- Afterwards the table has exactly these rows: rows that are not in this file are DELETED, with
-- their measurements in the table sensor_data. The other rows are updated or inserted by their id,
-- and the sequence of the id is moved past the ids of the table.
-- Another server or user: add -h <host> -p <port> -U <user> to psql.

BEGIN;
CREATE TEMP TABLE {STAGE} (LIKE sensors INCLUDING DEFAULTS) ON COMMIT DROP;
COPY {STAGE} ({quoted(columns)}) FROM stdin;
"""
    tail = f"""\\.
DELETE FROM sensor_data WHERE sensor_id NOT IN (SELECT "{KEY}" FROM {STAGE});
DELETE FROM sensors WHERE "{KEY}" NOT IN (SELECT "{KEY}" FROM {STAGE});
{disable}INSERT INTO sensors ({quoted(columns)}) OVERRIDING SYSTEM VALUE
    SELECT {selected} FROM {STAGE}
    ON CONFLICT ("{KEY}") DO {update};
{enable}-- The next new row gets an id after those of the table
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


class MissingPrivileges(BackupFileError):
    """The user of the web interface may not delete the rows, or their measurements, that a restore deletes."""

    def __init__(self, count: int) -> None:
        super().__init__(
            f"The table has {count} row{'s' if count != 1 else ''} that {'are' if count != 1 else 'is'} not in the "
            "backup. A restore deletes them with their measurements, which the database user of the web interface "
            "may not: it needs DELETE on the table sensors, and SELECT and DELETE on the table sensor_data."
        )


class DryRun(Exception):
    """Ends the transaction of a dry run, which is rolled back."""


def write(connection: Any, statement: str, params: tuple[Any, ...], row_id: int | None = None) -> Any:
    """
    Run a statement that writes rows.

    Raises
    ------
    BackupFileError
        If the table refuses the values: of another type than the column, or against one of its constraints. The
        error names the row, if given.
    """
    try:
        return connection.execute(statement, params)
    except (psycopg.DataError, psycopg.IntegrityError) as exc:
        reason = " ".join(line.strip() for line in str(exc).splitlines()[:2]).rstrip(".")
        where = "The backup" if row_id is None else f"The row {row_id} of the backup"
        raise BackupFileError(f"{where} does not fit the table: {reason}.") from None


def move_sequence(connection: Any, last: int) -> None:
    """Move the sequence of the id past `last`, an id that was inserted, so that the next row gets a free id."""
    (sequence,) = connection.execute(SEQUENCE).fetchone()
    if sequence is not None:
        (value,) = connection.execute(NEXT_VALUE, (sequence,)).fetchone()
        if value < last:
            connection.execute(SKIP_VALUES, (sequence, last - value))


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
        self.new: Rows = self.backup["rows"]
        self.old = decode_rows(data, list(types))
        self.added = [row_id for row_id in self.new if row_id not in self.old]
        self.changed = [
            row_id
            for row_id, row in self.new.items()
            if row_id in self.old and any(self.old[row_id][name] != value for name, value in row.items())
        ]
        self.removed = [row_id for row_id in self.old if row_id not in self.new]
        # The number of measurements of the removed rows by row, and whether there is a table of them
        self.measurements: dict[int, int] = {}
        self.has_data = False
        # The measurements arriving for a row that is removed do not change the token: it could never be confirmed
        self.token = digest(body, "\n".join(types), data)

    def read_measurements(self, connection: Any) -> None:
        """
        Count the measurements of the rows a restore deletes.

        Raises
        ------
        MissingPrivileges
            If the user may not delete the rows or their measurements.
        """
        if not self.removed:
            return
        may_delete, self.has_data, may_delete_data = connection.execute(ACCESS).fetchone()
        if not may_delete or (self.has_data and not may_delete_data):
            raise MissingPrivileges(len(self.removed))
        if self.has_data:
            self.measurements = dict(connection.execute(COUNT_DATA, (self.removed,)).fetchall())

    @staticmethod
    def describe(row: dict[str, str | None]) -> dict[str, Any]:
        """Return a row as an entry of a preview."""
        return {"id": row[KEY], "label": row.get("label") or ""}

    def counts(self, measurements: int) -> dict[str, int]:
        """Return the number of rows inserted, updated and deleted, and of the measurements deleted with them."""
        return {
            "added": len(self.added),
            "changed": len(self.changed),
            "removed": len(self.removed),
            "measurements": measurements,
        }

    def preview(self) -> dict[str, Any]:
        """Return the plan for the page, see :meth:`SensorsBackup.preview`."""

        def changed(row_id: int) -> dict[str, Any]:
            new, old = self.new[row_id], self.old[row_id]
            return self.describe(new) | {"details": ", ".join(name for name in new if new[name] != old[name])}

        def removed(row_id: int) -> dict[str, Any]:
            count = self.measurements.get(row_id, 0)
            return self.describe(self.old[row_id]) | {"details": f"{count} measurement{'s' if count != 1 else ''}"}

        section = {
            "title": "Rows",
            "added": [self.describe(self.new[row_id]) for row_id in self.added],
            "changed": [changed(row_id) for row_id in self.changed],
            "removed": [removed(row_id) for row_id in self.removed],
            "unchanged": len(self.new) - len(self.added) - len(self.changed),
        }
        about = {key: self.backup[key] for key in ("created", "webui_version")}
        deletes = {"rows": len(self.removed), "measurements": sum(self.measurements.values())}
        return {"backup": about, "sections": [section], "errors": [], "token": self.token, "deletes": deletes}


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

    @staticmethod
    def _plan(connection: Any, body: bytes) -> Plan:
        """Compare a backup file with the table, and count the measurements a restore deletes."""
        plan = Plan(body, *read_table(connection))
        plan.read_measurements(connection)
        return plan

    def preview(self, body: bytes) -> dict[str, Any]:
        """
        Tell what restoring a backup file would change. The rows are written like in a restore, but for the deletions,
        and the transaction is rolled back: what the table refuses is an error of the preview already.

        Returns
        -------
        dict
            Like :meth:`configdb.backup.ConfigBackup.preview`, with one section: the rows to insert (``added``), to
            update (``changed``) and to delete (``removed``, with the number of their measurements as ``details``).
            ``"deletes"`` is ``{"rows": int, "measurements": int}``: how much a restore deletes.

        Raises
        ------
        BackupFileError
            Also if a value of the backup is none of its column or against a constraint of the table.
        MissingPrivileges
        DataDatabaseError
        """
        parse(body)  # A file that is no backup is refused without asking the database
        plans: list[Plan] = []

        def action(connection: Any) -> None:
            plans.append(self._plan(connection, body))
            self._write(connection, plans[0], dry_run=True)
            raise DryRun()

        try:
            self._run(action)
        except DryRun:
            pass
        return plans[0].preview()

    @staticmethod
    def _write(connection: Any, plan: Plan, dry_run: bool = False) -> int:
        """
        Write the changes of a plan in the transaction of the connection.

        The rows that are not in the backup are deleted with their measurements; in a dry run they are disabled
        instead, and the sequence is left alone. The rows of the backup are written disabled and enabled at the end,
        so that a unique index on the enabled rows only sees them with their new values.

        Returns
        -------
        int
            The number of measurements deleted.

        Raises
        ------
        BackupFileError
            If the table refuses a value, see :func:`write`.
        """
        measurements = 0
        if plan.removed and dry_run:
            connection.execute(DISABLE_ROWS, (plan.removed,))
        elif plan.removed:
            if plan.has_data:
                measurements = connection.execute(DELETE_DATA, (plan.removed,)).rowcount
            connection.execute(DELETE_ROWS, (plan.removed,))
        staged = ENABLED_COLUMN in plan.columns
        others = [name for name in plan.columns if name not in (KEY, ENABLED_COLUMN)]
        if staged and plan.changed:
            connection.execute(DISABLE_ROWS, (plan.changed,))
        if others and plan.changed:
            assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in others)
            update = sql.SQL("UPDATE {} SET {} WHERE {} = %s").format(TABLE, assignments, sql.Identifier(KEY))
            for row_id in plan.changed:
                write(connection, update.as_string(), (*(plan.new[row_id][name] for name in others), row_id), row_id)
        # OVERRIDING SYSTEM VALUE: the id of the backup also if the column is an identity column
        insert = sql.SQL("INSERT INTO {} ({}) OVERRIDING SYSTEM VALUE VALUES ({})").format(
            TABLE,
            sql.SQL(", ").join(sql.Identifier(name) for name in plan.columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in plan.columns),
        )
        for row_id in plan.added:
            values = tuple(FALSE if name == ENABLED_COLUMN else plan.new[row_id][name] for name in plan.columns)
            write(connection, insert.as_string(), values, row_id)
        if staged:
            enable = sql.SQL("UPDATE {} SET {} = %s WHERE {} = %s").format(
                TABLE, sql.Identifier(ENABLED_COLUMN), sql.Identifier(KEY)
            )
            for row_id in (*plan.changed, *plan.added):
                if plan.new[row_id][ENABLED_COLUMN] != FALSE:
                    write(connection, enable.as_string(), (plan.new[row_id][ENABLED_COLUMN], row_id), row_id)
        if plan.added and not dry_run:
            move_sequence(connection, max(plan.added))
        return measurements

    def restore(self, body: bytes, token: str) -> dict[str, int]:
        """
        Make the table equal to a backup file, in one transaction: the rows that are not in the backup are deleted
        with their measurements.

        Parameters
        ----------
        body: bytes
            The backup file.
        token: str
            The token of the preview of the file.

        Returns
        -------
        dict
            The number of rows ``added``, ``changed`` and ``removed``, and of the ``measurements`` deleted.

        Raises
        ------
        BackupFileError
        MissingPrivileges
        StaleRestore
            If the token is not the one of the preview as it is now. Nothing was changed.
        DataDatabaseError
        """

        def action(connection: Any) -> dict[str, int]:
            connection.execute(LOCK_ROWS)
            plan = self._plan(connection, body)
            if plan.token != token:
                raise DatabaseChanged()
            return plan.counts(self._write(connection, plan))

        try:
            return self._run(action)
        except DatabaseChanged:
            raise StaleRestore(self.preview(body)) from None
