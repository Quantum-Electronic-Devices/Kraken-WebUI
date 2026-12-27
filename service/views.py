"""
Views of the admin settings JSON API. All endpoints are restricted to admins (superusers).

* ``settings/``: ``GET`` the effective settings, ``PATCH`` the values stored on the settings page. The saves are
  queued: one after the other, each stored and applied before the next starts (see :func:`settings_view`).
* ``settings/test/``: ``POST`` a connection test of a database, the MQTT broker or the SMTP server.
* ``settings/test-email/``: ``POST`` an email to the admin's own address.
* ``users/``: ``GET`` the user accounts, ``POST`` a new one.
* ``users/<uuid>/``: ``PATCH`` or ``DELETE`` a user account, by the UUID of the user (404 for an unknown one).
* ``users/<uuid>/welcome/``: ``POST`` the welcome email of a user, see :mod:`service.welcome`.

The settings views are async: a change is applied on the event loop of the ASGI server, which runs the MQTT listener
(see :mod:`service.apply`). Every successful change is logged at INFO level, without the values of secrets.
"""

import asyncio
import logging
import time
import uuid
import weakref
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST

from config.env_models import DjangoSettings, startup_settings
from config.settings_sources import is_set
from configdb.repository import parse_revision
from core.api import (
    ADMIN_REQUIRED_MESSAGE,
    admin_required,
    async_admin_required,
    async_json_body,
    error_response,
    json_body,
)
from core.ratelimit import CONNECTION_TESTS_PER_USER, WELCOME_PASSWORD_CHECKS
from core.version import app_version
from realtime import events
from service import datapool, effective, mail, verification, welcome
from service.apply import apply_settings
from service.connection import (
    check_config_database,
    check_data_database,
    check_email,
    check_mqtt,
    failure,
    success,
)
from service.models import ServiceSettings
from service.password_change import set_must_change_password
from service.roles import role_of, set_role
from service.users import (
    PASSWORD_TRIES_EXCEEDED,
    admin_change,
    check_current_password,
    clean_user_data,
    email_in_use,
    guard_admin_change,
    record_change,
    record_role_change,
    user_dict,
    user_dicts,
    user_revision,
    username_in_use,
)
from service.validation import InvalidValuesError, LockedFieldsError, clean_values

logger = logging.getLogger(__name__)

User = get_user_model()


def environment_only() -> dict[str, Any]:
    """
    Return the settings that can only be set in the environment and take effect at startup. Read-only.

    Returns
    -------
    dict
        ``debug``, ``allowed_hosts``, ``csrf_trusted_origins``, ``secure_cookies``, ``secret_key_configured`` (whether
        a fixed ``DJANGO_SECRET_KEY`` is set; the key itself is never returned), ``database_path`` and ``version``.
    """
    return {
        "debug": settings.DEBUG,
        "allowed_hosts": list(settings.ALLOWED_HOSTS),
        "csrf_trusted_origins": list(settings.CSRF_TRUSTED_ORIGINS),
        "secure_cookies": settings.SESSION_COOKIE_SECURE,
        "secret_key_configured": is_set(startup_settings(DjangoSettings), "django_secret_key"),
        "database_path": str(settings.DATABASES["default"]["NAME"]),
        "version": app_version(),
    }


# The revision of settings that were never saved on the settings page
INITIAL_REVISION = "initial"
STALE_SETTINGS_MESSAGE = "The settings were changed by someone else."
# The queue of the settings saves of each event loop, see settings_view
_save_queues: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def settings_revision(instance: ServiceSettings | None) -> str:
    """
    Return the revision of the stored settings: the time of their last change, :data:`INITIAL_REVISION` if they were
    never saved.
    """
    updated_at = instance.updated_at if instance is not None else None
    return updated_at.isoformat() if updated_at is not None else INITIAL_REVISION


@sync_to_async
def settings_body() -> dict[str, Any]:
    """Return the body of ``GET settings/``. Reads the database in a thread: await it."""
    instance = ServiceSettings.objects.select_related("updated_by").filter(pk=1).first()
    return {
        "fields": effective.describe(),
        "environment_only": environment_only(),
        **effective.change_of(instance),
        "revision": settings_revision(instance),
    }


class StaleSettingsError(Exception):
    """The settings were saved by someone else since the revision a save is based on."""


@sync_to_async
def update_settings(data: dict[str, Any], user: Any, revision: str | None = None) -> list[str]:
    """
    Validate and store the values sent by the settings page. Writes the database in a thread: await it.

    Parameters
    ----------
    data: dict
        The changed fields. A string sets a value, null clears it. Omitted fields are kept.
    user: User
        The admin making the change.
    revision: str or None, default=None
        The revision the change is based on (see :func:`settings_revision`). None stores the values regardless.

    Returns
    -------
    list of str
        The fields whose value changed.

    Raises
    ------
    LockedFieldsError
    InvalidValuesError
    StaleSettingsError
        If the settings were saved since `revision`. Nothing is stored.
    """
    cleaned = clean_values(data)
    with transaction.atomic():
        instance = ServiceSettings.load()
        if revision is not None and revision != settings_revision(instance):
            raise StaleSettingsError(STALE_SETTINGS_MESSAGE)
        changed = [name for name, value in cleaned.items() if getattr(instance, name) != value]
        if changed:
            for name in changed:
                setattr(instance, name, cleaned[name])
            instance.updated_at = timezone.now()
            instance.updated_by = user
            instance.save()
    return changed


def _settings_error(exc: Exception) -> JsonResponse:
    if isinstance(exc, LockedFieldsError):
        return error_response(str(exc), status=409, details={"locked": exc.fields})
    assert isinstance(exc, InvalidValuesError)
    return error_response(str(exc), status=422, details=exc.errors)


# The saves being stored and applied, kept until they are done, see _save_settings()
_unfinished_saves: set[asyncio.Task[HttpResponseBase | None]] = set()


async def _store_and_apply(data: dict[str, Any], user: Any, revision: str | None) -> HttpResponseBase | None:
    """Store the values and apply the changed ones, one save after the other. Return the error, if any."""
    async with _save_queues.setdefault(asyncio.get_running_loop(), asyncio.Lock()):
        try:
            changed = await update_settings(data, user, revision)
        except StaleSettingsError as exc:
            return error_response(str(exc), status=412, details=await settings_body())
        except (LockedFieldsError, InvalidValuesError) as exc:
            return _settings_error(exc)
        if changed:
            logger.info("service: %s changed %s", user.get_username(), ", ".join(changed))
            await apply_settings(changed)
            events.notify(events.SETTINGS)  # the "Live" line of the other settings pages
    return None


@async_json_body
async def _save_settings(request: HttpRequest, data: dict[str, Any]) -> HttpResponseBase:
    """
    Store and apply the values of a ``PATCH`` of :func:`settings_view`, return the new ``GET`` body or the error.

    A browser that closes the connection cancels the view, but not the save: values that are stored are applied too.
    """
    user = await request.auser()
    revision = parse_revision(request.headers.get("If-Match", "")) or None
    task = asyncio.ensure_future(_store_and_apply(data, user, revision))
    _unfinished_saves.add(task)
    task.add_done_callback(_unfinished_saves.discard)
    return await asyncio.shield(task) or JsonResponse(await settings_body())


@require_http_methods(["GET", "PATCH"])
@async_admin_required
async def settings_view(request: HttpRequest) -> HttpResponseBase:
    """
    Return or change the settings.

    ``GET`` returns ``{"fields": [...], "environment_only": {...}, "updated_at": ..., "updated_by": ...}``, see
    :func:`service.effective.describe` and :func:`environment_only`.

    ``PATCH`` with ``{"<field>": <value>, ...}`` stores the values, applies them right away and returns the new
    ``GET`` body. A value sets the field, null clears it (the default is used again), omitted fields are kept. Fields
    set in the environment cannot be changed (409), invalid values are rejected with the errors per field (422). A
    change of the server of a password needs the current password in ``"confirm_passwords": {"<password field>":
    "<password>"}``, see :func:`service.validation.clean_values`; it is only compared, never stored.

    With the header ``If-Match: "<revision>"`` (the ``revision`` of the ``GET`` body, parsed by
    :func:`configdb.repository.parse_revision`) nothing is stored if another admin saved since: the response is
    ``412`` with the current ``GET`` body in ``details``, which the page merges with its edits. Without the header the
    values are stored regardless.

    The saves are queued: each one is stored and applied before the next one starts, so the second of two saves at
    the same moment is checked against the first.
    """
    if request.method == "PATCH":
        return await _save_settings(request)
    return JsonResponse(await settings_body())


@require_POST
@async_admin_required
@async_json_body
async def test_connection(request: HttpRequest, data: dict[str, Any]) -> HttpResponseBase:
    """
    Test the connection to the configuration database, the sensor data database, the MQTT broker or the SMTP server.

    The body is ``{"target": "config_db" | "data_db" | "mqtt" | "email", "overrides": {"<field>": <value>, ...}}``.
    The optional overrides are unsaved values of the settings page, validated like ``PATCH settings/``; they replace
    the stored values for this test only. Returns
    ``{"ok": bool, "message": str, "latency_ms": float | null, "warning": bool}``, also
    if the connection fails, or ``429`` if the admin started too many tests (see :func:`_test_limited`).
    """
    target = data.get("target")
    errors = {}
    if target not in effective.CONNECTION_GROUPS:
        errors["target"] = [f"Must be one of {', '.join(effective.CONNECTION_GROUPS)}."]
    cleaned = _test_overrides(data, ("target", "overrides"), errors)
    if isinstance(cleaned, JsonResponse):
        return cleaned
    if (limited := _test_limited(await request.auser())) is not None:
        return limited
    if target == effective.GROUP_EMAIL:
        config = await sync_to_async(effective.email_settings)(cleaned)
        result = await sync_to_async(check_email, thread_sensitive=False)(config)
        if not result["ok"]:
            logger.error("service: SMTP connection test failed: %s", result["message"])
    elif target == effective.GROUP_CONFIG_DB:
        config = await sync_to_async(effective.config_database_settings)(cleaned)
        result = await sync_to_async(check_config_database, thread_sensitive=False)(config)
    elif target == effective.GROUP_DATA_DB:
        config = await sync_to_async(effective.data_database_settings)(cleaned)
        result = await sync_to_async(check_data_database, thread_sensitive=False)(config)
        await sync_to_async(_report_data_read)(config, result)
    else:
        config = await sync_to_async(effective.mqtt_settings)(cleaned)
        result = await check_mqtt(config)
    return JsonResponse(result)


def _report_data_read(config: dict[str, Any], result: dict[str, Any]) -> None:
    """
    Tell the monitor of the sensor data database what a connection test that succeeded found out about reading the
    table ``sensor_data``, so that the status follows a privilege granted or revoked meanwhile. Only if the test
    connected like the web interface does, i.e. with the saved settings: unsaved values may name another server or
    user. The timeout does not matter.
    """
    connection = {key: value for key, value in config.items() if key != "timeout"}
    saved = {key: value for key, value in effective.data_database_settings().items() if key != "timeout"}
    if result["ok"] and connection == saved:
        datapool.report_data_read(not result["warning"])


TESTS_EXCEEDED = "Too many connection tests. Try again in a minute."


def _test_limited(user: Any) -> JsonResponse | None:
    """
    Count a valid test of an admin; the ``429`` response if :data:`core.ratelimit.CONNECTION_TESTS_PER_USER` are
    reached, so that the tests cannot scan hosts and ports.
    """
    if CONNECTION_TESTS_PER_USER.hit(str(user.pk)):
        return None
    logger.warning("service: %s started too many connection tests", user.get_username())
    return error_response(TESTS_EXCEEDED, status=429)


def _test_overrides(
    data: dict[str, Any], allowed: tuple[str, ...], errors: dict[str, list[str]] | None = None
) -> dict[str, Any] | JsonResponse:
    """Return the validated unsaved values of a test, or the error response with `errors` and those of the body."""
    errors = {name: ["Unknown field."] for name in data if name not in allowed} | (errors or {})
    overrides = data.get("overrides", {})
    if not isinstance(overrides, dict):
        errors["overrides"] = ["Must be an object."]
    if errors:
        return error_response("Invalid connection test.", status=422, details=errors)
    try:
        return clean_values(overrides)
    except (LockedFieldsError, InvalidValuesError) as exc:
        return _settings_error(exc)


TEST_EMAIL_SUBJECT = "Kraken test email"
TEST_EMAIL_BODY = """Hello {name},

this is a test email of the Kraken web interface. The SMTP settings work.
"""


@sync_to_async(thread_sensitive=False)
def _send_test_email(user: Any, config: dict[str, Any]) -> dict[str, Any]:
    """Send the test email to the address of `user`, in a thread: await it. The result is like a connection test."""
    start = time.monotonic()
    try:
        mail.send_now(
            user.email,
            TEST_EMAIL_SUBJECT,
            TEST_EMAIL_BODY.format(name=mail.greeting_name(user)),
            config,
        )
    except ValueError as exc:
        return failure(str(exc))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        server = f"{config['host']}:{config['port']}"
        reason = mail.describe_error(exc, config["host"])
        logger.error("service: %s cannot send a test email through %s: %s.", user.get_username(), server, reason)
        return failure(f"Cannot send the email through the SMTP server {server}: {reason}.")
    return success(f"Sent a test email to {user.email}.", start)


@require_POST
@async_admin_required
@async_json_body
async def test_email(request: HttpRequest, data: dict[str, Any]) -> HttpResponseBase:
    """
    Send a test email to the address of the admin.

    The body is ``{"overrides": {"<field>": <value>, ...}}``, unsaved values of the settings page like for
    :func:`test_connection`, and counted with its tests. Returns
    ``{"ok": bool, "message": str, "latency_ms": float | null, "warning": bool}``, also if sending
    fails.
    """
    cleaned = _test_overrides(data, ("overrides",))
    if isinstance(cleaned, JsonResponse):
        return cleaned
    user: Any = await request.auser()  # An admin, see async_admin_required
    if not user.email:
        return JsonResponse(failure("Your account has no email address. Add one on your profile page."))
    if (limited := _test_limited(user)) is not None:
        return limited
    config = await sync_to_async(effective.email_settings)(cleaned)
    result = await _send_test_email(user, config)
    if result["ok"]:
        logger.info("service: %s sent a test email", user.get_username())
    return JsonResponse(result)


def _log_user_change(request: HttpRequest, user: Any, changes: list[str], renamed_from: str | None = None) -> None:
    name = renamed_from or user.get_username()
    logger.info("service: %s changed user %r: %s", request.user.get_username(), name, ", ".join(changes))
    if renamed_from is not None:
        logger.info("service: %s renamed user %r to %r", request.user.get_username(), name, user.get_username())
    if user.pk == request.user.pk and "role" in changes:
        logger.info("service: %s demoted their own account to %s", user.get_username(), role_of(user))


def _password_errors(password: str, user: Any) -> JsonResponse | None:
    try:
        validate_password(password, user)
    except ValidationError as exc:
        return error_response("The password is invalid.", status=422, details={"password": list(exc.messages)})
    return None


@sensitive_variables("data", "cleaned", "password")
@json_body
def _create_user(request: HttpRequest, data: dict[str, Any]) -> HttpResponse:
    cleaned, errors = clean_user_data(data)
    for name in ("username", "password"):
        if name not in data:
            errors[name] = ["This field is required."]
    if "email" in cleaned and (message := email_in_use(cleaned["email"])) is not None:
        errors["email"] = [message]
    if errors:
        return error_response("The user is invalid.", status=422, details=errors)
    if (message := username_in_use(cleaned["username"])) is not None:
        return error_response(message, status=409)
    password = cleaned.pop("password")
    role = cleaned.pop("role", "viewer")
    user = User(**cleaned)
    set_role(user, role)
    if (response := _password_errors(password, user)) is not None:
        return response
    user.set_password(password)
    try:
        with transaction.atomic():
            user.save()
            record_change(request.user)
            verification.set_verified(user, True)  # An address set by an admin counts as confirmed
            set_must_change_password(user, True)  # The admin knows the password
    except IntegrityError:
        return error_response(f"A user named {cleaned['username']!r} already exists.", status=409)
    _log_user_change(request, user, ["created", *sorted(data)])
    return JsonResponse(user_dict(user), status=201)


@require_http_methods(["GET", "POST"])
@admin_required
def users(request: HttpRequest) -> HttpResponse:
    """
    List the user accounts or create a new one.

    ``GET`` returns a list of users in the natural order of their usernames ("user2" before "User10"), see
    :func:`service.users.user_dict`.

    ``POST`` with ``{"username": ..., "password": ..., "role": "viewer" | "editor" | "admin", "first_name": ...,
    "last_name": ..., "email": ..., "is_active": ...}`` creates a user (201). The username is read like the login form
    reads it (NFKC, see :func:`service.users.clean_user_data`). The password must pass the password validators (422).
    A duplicate username is rejected with 409, an email address of another user (ignoring the case) with 422. The user
    must change the password after signing in, see :mod:`service.password_change`. The page sends the welcome email
    afterwards, see :func:`user_welcome`.
    """
    if request.method == "POST":
        return _create_user(request)
    return JsonResponse(user_dicts(), safe=False)


# The error of a change based on an older revision of the user (If-Match), see user_detail()
USER_CHANGED = "The user was changed by someone else."
# The error of a demotion of the own account without the current password
OWN_ROLE_PASSWORD_REQUIRED = "Enter your current password to change your own role."


def _stale(request: HttpRequest, user: Any) -> JsonResponse | None:
    """
    Check that `user` was not changed since the revision in ``If-Match``, if any (see :func:`user_detail`). Returns the
    412 response with the current user, or None.
    """
    revision = parse_revision(request.headers.get("If-Match", ""))
    if revision and revision != user_revision(user):
        return error_response(USER_CHANGED, status=412, details=user_dict(user))
    return None


@sensitive_variables("current_password")
def _refusal(request: HttpRequest, user: Any, cleaned: dict[str, Any], current_password: Any) -> JsonResponse | None:
    """
    Check that `user` was not changed since the revision in ``If-Match`` (412, see :func:`_stale`), the guard rails
    of a change of `user` (409, see :func:`service.users.guard_admin_change`) and the current password of an admin
    demoting their own account (422). Returns the error response, or None if the change may be made.
    """
    if (response := _stale(request, user)) is not None:
        return response
    reason = guard_admin_change(request.user, user, role=cleaned.get("role"), is_active=cleaned.get("is_active"))
    if reason is not None:
        return error_response(reason, status=409)
    if user.pk == request.user.pk and cleaned.get("role", "admin") != "admin":
        message = check_current_password(user, current_password, OWN_ROLE_PASSWORD_REQUIRED)
        if message is not None:
            return error_response(message, status=422, details={"current_password": [message]})
    return None


@sensitive_variables("data", "cleaned", "password")
@json_body
def _update_user(request: HttpRequest, data: dict[str, Any], user: Any) -> HttpResponse:
    # The current password is only needed to demote the own account, see user_detail(); ignored otherwise
    cleaned, errors = clean_user_data({k: v for k, v in data.items() if k != "current_password"})
    if "email" in cleaned and (message := email_in_use(cleaned["email"], exclude=user)) is not None:
        errors["email"] = [message]
    if "username" in cleaned and (message := username_in_use(cleaned["username"], exclude=user)) is not None:
        errors["username"] = [message]
    if errors:
        return error_response("The user is invalid.", status=422, details=errors)
    if (response := _refusal(request, user, cleaned, data.get("current_password"))) is not None:
        return response
    password = cleaned.pop("password", None)
    # The form of the users page sends all fields: only those with another value (and a password) are changes
    current = {"role": role_of(user)} | {name: getattr(user, name) for name in cleaned if name != "role"}
    changed = sorted(name for name, value in cleaned.items() if value != current[name])
    if password is not None:
        changed = sorted([*changed, "password"])
    if not changed:
        return JsonResponse(user_dict(user))  # Nothing to save: the last change stays as it is
    old_username = user.get_username()
    if (response := _apply_user_changes(request, user, cleaned, changed, password)) is not None:
        return response
    _log_user_change(request, user, changed, renamed_from=old_username if "username" in changed else None)
    return JsonResponse(user_dict(user))


@sensitive_variables("password")
def _apply_user_changes(
    request: HttpRequest, user: Any, cleaned: dict[str, Any], changed: list[str], password: str | None
) -> JsonResponse | None:
    """
    Set the cleaned values (and the new password) on `user` and save it, see :func:`_save_user`. Returns the error
    response of an invalid password or of a username taken meanwhile, or None once saved.
    """
    if "role" in cleaned:
        set_role(user, cleaned.pop("role"))
    for name, value in cleaned.items():
        setattr(user, name, value)
    if password is not None:
        if (response := _password_errors(password, user)) is not None:
            return response
        user.set_password(password)
    try:
        _save_user(request, user, changed)
    except IntegrityError:
        # The username was taken meanwhile, e.g. by a user created at the same time
        message = f"A user named {user.get_username()!r} already exists."
        return error_response("The user is invalid.", status=422, details={"username": [message]})
    return None


def _save_user(request: HttpRequest, user: Any, changed: list[str]) -> None:
    """
    Save a user changed by an admin; `changed` are the names of the fields with another value, and "password" for a
    new password set by the admin.
    """
    own = user.pk == request.user.pk
    new_password = "password" in changed
    with transaction.atomic():
        user.save()
        record_change(request.user)
        if "role" in changed:
            record_role_change(user, request.user)  # Who changed it, for the users page of the other admins
        if "email" in changed:  # Only another address is set by the admin
            verification.set_verified(user, True)  # An address set by an admin counts as confirmed
        if new_password and not own:
            set_must_change_password(user, True)  # The admin knows the password; their own they may keep
    if new_password and own:
        update_session_auth_hash(request, user)  # Changing the own password must not log out


@require_http_methods(["PATCH", "DELETE"])
@admin_required
def user_detail(request: HttpRequest, user_id: uuid.UUID) -> HttpResponse:
    """
    Change or delete a user account, given by its UUID (the ``id`` of :func:`service.users.user_dict`).

    ``PATCH`` with any of ``username``, ``role``, ``is_active``, ``first_name``, ``last_name``, ``email`` and
    ``password`` returns the changed user. A new username is checked like one of a new user (see :func:`users`); the
    username of another user is rejected with 422, like an email address of another user (ignoring the case). A
    renamed user stays signed in: the session refers to the user by its id. ``DELETE`` returns 204.

    An admin cannot deactivate or delete their own account, and the last active admin can never be demoted,
    deactivated or deleted (409). An admin may demote their own account while another active admin is left, with the
    current password in ``current_password`` (422 if it is missing or wrong, see
    :func:`service.users.check_current_password`). The changes are made one at a time, see
    :func:`service.users.admin_change`; an admin who was demoted meanwhile gets 403.

    With the header ``If-Match: "<revision>"`` (see :func:`service.users.user_revision`) nothing is changed or deleted
    if the user was changed since, e.g. by another admin at the same moment: the answer is ``412`` with the current
    user in ``details``, before the guard rails (409). Without the header the change is made regardless. Setting a
    password alone does not change the revision.
    """
    # One change at a time, each reading the users anew: two admins demoting each other at the same time must not
    # leave the web interface without an admin
    with admin_change():
        # By the id: the username may have been changed meanwhile
        signed_in: Any = request.user  # Signed in, see admin_required
        actor = User.objects.filter(pk=signed_in.pk, is_superuser=True, is_active=True)
        if not actor.exists():
            return error_response(ADMIN_REQUIRED_MESSAGE, status=403)  # Demoted meanwhile
        user = User.objects.filter(pk=user_id).first()
        if user is None:
            return error_response(f"No user with id {user_id}.", status=404)
        if request.method == "PATCH":
            return _update_user(request, user)
        if (response := _stale(request, user)) is not None:
            return response
        reason = guard_admin_change(request.user, user, delete=True)
        if reason is not None:
            return error_response(reason, status=409)
        user.delete()
        record_change(request.user)
    _log_user_change(request, user, ["deleted"])
    return HttpResponse(status=204)


# The welcome emails being prepared or sent, kept until they are done, see user_welcome()
_unfinished_welcomes: set[asyncio.Task[HttpResponse]] = set()


@sensitive_variables("data", "password")
def _prepare_welcome(request: HttpRequest, user_id: uuid.UUID, data: dict[str, Any]) -> HttpResponse | welcome.Welcome:
    """Check the request of :func:`user_welcome` and prepare the email: the error, the result, or the email to send."""
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return error_response(f"No user with id {user_id}.", status=404)
    password, errors = welcome.clean_request(data)
    if not errors and not user.email:
        errors["email"] = [welcome.NO_ADDRESS]
    if not errors and password is not None:
        # Every check counts, the correct ones too: the answer must not serve to guess the password of the user
        if not WELCOME_PASSWORD_CHECKS.hit(str(user.pk)):
            logger.warning(
                "service: %s checked the password of %r for a welcome email too often",
                request.user.get_username(),
                user.get_username(),
            )
            errors["password"] = [PASSWORD_TRIES_EXCEEDED]
        elif not user.check_password(password):
            errors["password"] = [welcome.WRONG_PASSWORD]
    if errors:
        return error_response("The welcome email is invalid.", status=422, details=errors)
    prepared = welcome.prepare(request, user, password)
    return prepared if isinstance(prepared, welcome.Welcome) else JsonResponse(prepared)


async def _welcome(request: HttpRequest, user_id: uuid.UUID, data: dict[str, Any]) -> HttpResponse:
    """Prepare and send the welcome email of :func:`user_welcome`, return the answer."""
    prepared = await sync_to_async(_prepare_welcome)(request, user_id, data)
    if isinstance(prepared, HttpResponse):
        return prepared
    admin = (await request.auser()).get_username()
    return JsonResponse(await sync_to_async(welcome.send, thread_sensitive=False)(prepared, admin))


@require_POST
@async_admin_required
@async_json_body
async def user_welcome(request: HttpRequest, data: dict[str, Any], user_id: uuid.UUID) -> HttpResponseBase:
    """
    Send the welcome email of a user, given by its UUID (404 for an unknown one), see :mod:`service.welcome`.

    The page asks for it right after creating the user (see :func:`users`). The body is
    ``{"include_password": bool, "password": str}``; the password is only needed, and only included,
    if ``include_password`` is true, and must be the current password of the user (422 otherwise): the email cannot
    carry any other text. The password is checked at most ``WELCOME_PASSWORD_CHECKS`` times per user and window (422
    above it, see :mod:`core.ratelimit`), so that the answer cannot be used to guess it. The user needs an email
    address (422). Returns ``{"sent": bool, "message": str}``, also if the email was not sent, e.g. without an SMTP
    server or after too many emails to the address.

    The email is sent while the admin waits, in a thread of its own. If the admin leaves the page meanwhile, the ASGI
    server cancels the view, but not the email: it is prepared and sent to the end, and its result is logged.
    """
    task = asyncio.ensure_future(_welcome(request, user_id, data))
    _unfinished_welcomes.add(task)
    task.add_done_callback(_unfinished_welcomes.discard)
    return await asyncio.shield(task)
