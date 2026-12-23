"""
Views of the backup JSON API. All endpoints are restricted to admins (superusers).

* ``backup/config/``: ``GET`` the backup of the configuration database, an archive for ``mongorestore``
  (``.tar.gz``), see :mod:`configdb.backup`. ``422`` if the database has invalid documents, which ``details`` lists:
  no backup is made.
* ``backup/sensors/``: ``GET`` the backup of the table ``sensors`` of the sensor data database, a script for ``psql``
  (``.sql.gz``), see :mod:`configdb.data_backup`.
* ``backup/config/restore/`` and ``backup/sensors/restore/``: ``POST`` a backup file, compressed with gzip or not, as
  the body. Without a query, the answer is the preview of the restore and nothing is changed. With
  ``?confirm=<token>``, the token of the preview, the backup is restored and the answer is ``{"restored": ...}`` with
  the numbers of changes.

Errors: ``422`` the file is no backup or does not fit the database, ``409`` the database is not as in the preview the
restore was confirmed with (``details`` holds the new preview), ``502`` and ``503`` the database refused the request or
is unavailable. A file larger than ``RESTORE_MAX_SIZE``, itself or decompressed, is refused with ``413``, see
:mod:`core.bodylimit`.

Every restore is logged at INFO level with the admin and the numbers of changes.
"""

import logging
from collections.abc import Callable
from functools import wraps

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from configdb import backup as config_files
from configdb import data_backup as sensors_files
from configdb.backup import (
    BackupFileError,
    ConfigBackup,
    FileTooLarge,
    InvalidDocuments,
    StaleRestore,
    compress,
    decompress,
    filename,
)
from configdb.data_backup import SensorsBackup
from configdb.datadb import DataDatabaseError
from configdb.repository import DatabaseRefused, DatabaseUnavailable, get_repository
from configdb.views import database_error_response
from core.api import admin_required, error_response
from core.bodylimit import body_limit, read_file

logger = logging.getLogger(__name__)


def config_backup() -> ConfigBackup:
    """Return the backup of the configuration database of the effective settings."""
    repository = get_repository()
    return ConfigBackup(repository.client, repository.database_name, enabled_rows=SensorsBackup().enabled)


def _answer(action: Callable[[], HttpResponse]) -> HttpResponse:
    """Run the action of a view and translate the errors of the backups and the databases."""
    try:
        return action()
    except BackupFileError as exc:
        return error_response(str(exc), status=422)
    except InvalidDocuments as exc:
        return error_response(str(exc), status=422, details=exc.errors)
    except StaleRestore as exc:
        return error_response(str(exc), status=409, details=exc.preview)
    except DataDatabaseError as exc:
        logger.warning("The sensor data database is unavailable: %s", exc)
        return error_response("The sensor data database is unavailable.", status=503, details=str(exc))
    except (DatabaseRefused, DatabaseUnavailable) as exc:
        return database_error_response(exc, admin=True)  # The views are for admins only


def _download(backup: tuple[str, bytes], prefix: str, suffix: str) -> HttpResponse:
    """Return a backup, the time it was made and its content, as a compressed file to save."""
    created, content = backup
    response = HttpResponse(compress(content), content_type="application/gzip")
    response["Content-Disposition"] = f'attachment; filename="{filename(prefix, created, suffix)}"'
    return response


@require_GET
@admin_required
def config(request: HttpRequest) -> HttpResponse:  # pylint: disable=unused-argument
    """Download the backup of the configuration database."""
    return _answer(lambda: _download(config_backup().export(), config_files.FILE_PREFIX, config_files.FILE_SUFFIX))


@require_GET
@admin_required
def sensors(request: HttpRequest) -> HttpResponse:  # pylint: disable=unused-argument
    """Download the backup of the table ``sensors``."""
    return _answer(lambda: _download(SensorsBackup().export(), sensors_files.FILE_PREFIX, sensors_files.FILE_SUFFIX))


def file_body(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """
    Pass the content of the backup file of the request body to a view as its second argument. 413 for a file that is too
    large, itself or decompressed, 422 for a compressed file that is damaged.
    """

    @wraps(view)
    def wrapper(request: HttpRequest) -> HttpResponse:
        try:
            body = read_file(request)
            if body is None:
                raise FileTooLarge()
            return view(request, decompress(body, body_limit(request.path)))
        except FileTooLarge:
            return error_response("The file is larger than the web interface accepts.", status=413)
        except BackupFileError as exc:
            return error_response(str(exc), status=422)

    return wrapper


def _changes(counts: dict[str, int]) -> str:
    """Return the numbers of changes for the log, e.g. ``2 added, 1 changed``."""
    return ", ".join(f"{count} {name}" for name, count in counts.items())


@require_POST
@admin_required
@file_body
def restore_config(request: HttpRequest, body: bytes) -> HttpResponse:
    """Preview or, with ``?confirm=<token>``, restore a backup of the configuration database."""

    def action() -> HttpResponse:
        backup, token = config_backup(), request.GET.get("confirm")
        if token is None:
            return JsonResponse(backup.preview(body))
        restored = backup.restore(body, token, user=str(request.user.pk))
        summary = "; ".join(f"{name}: {_changes(counts)}" for name, counts in restored.items())
        logger.info("service: %s restored a backup of the configuration (%s)", request.user.get_username(), summary)
        return JsonResponse({"restored": restored})

    return _answer(action)


@require_POST
@admin_required
@file_body
def restore_sensors(request: HttpRequest, body: bytes) -> HttpResponse:
    """Preview or, with ``?confirm=<token>``, restore a backup of the table ``sensors``."""

    def action() -> HttpResponse:
        backup, token = SensorsBackup(), request.GET.get("confirm")
        if token is None:
            return JsonResponse(backup.preview(body))
        restored = backup.restore(body, token)
        logger.info(
            "service: %s restored a backup of the table sensors (%s)", request.user.get_username(), _changes(restored)
        )
        return JsonResponse({"restored": {"Rows": restored}})

    return _answer(action)
