"""
Reading the configuration from environment variables with django-environ.

The variable names follow the Kraken sensor daemon, so that both containers can share one environment file. Secrets
can either be passed directly or, following the Docker secrets convention, as a file whose path is given in the
variable with the suffix ``_FILE``, e.g. ``CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/db_password``.
:class:`environ.FileAwareEnv` handles both; values are parsed with its casts (``env.bool``, ``env.int``,
``env.float``, ``env.list`` and ``env(..., cast=...)``).

Three settings differ from the django-environ defaults:

* Files are not cached, so the settings page always reflects the current environment.
* A ``_FILE`` secret that cannot be read (missing, no permission, not text) is ignored with a warning instead of
  stopping the server: the variable without the suffix, or the default, is used instead.
* ``escape_proxy`` is on. A value starting with ``$`` refers to another variable (``MQTT_HOST=$BROKER``); write
  ``\\$`` for a literal dollar sign at the start, e.g. a password ``\\$ecret``.
"""

import logging
import os
from collections.abc import Collection

import environ
from environ.fileaware_mapping import FileAwareMapping

logger = logging.getLogger(__name__)


def text(value: str) -> str:
    """
    Cast for string settings: drop the line break at the end of a secret file (``echo secret > file``).

    Parameters
    ----------
    value: str
        The raw value.

    Returns
    -------
    str
        The value without trailing line breaks.
    """
    return value.rstrip("\r\n")


def optional_text(value: str) -> str | None:
    """
    Cast for optional string settings such as credentials: like :func:`text`, but an empty value means "not set".

    Parameters
    ----------
    value: str
        The raw value.

    Returns
    -------
    str or None
        The value without trailing line breaks, or None if nothing is left.
    """
    return text(value) or None


class SecretFileMapping(FileAwareMapping):
    """
    A :class:`FileAwareMapping` that does not cache the contents of ``_FILE`` secrets and ignores a secret file that
    cannot be read, see the module docstring. django-environ raises in that case, which stopped the server.
    """

    def __init__(self) -> None:
        super().__init__(cache=False)
        # The unreadable files already warned about, by variable: the settings are read again on every request
        self._warned: dict[str, str] = {}

    def __getitem__(self, key: str) -> str:
        path = self.env.get(f"{key}_FILE")
        if path:
            try:
                with open(path, encoding="utf-8") as file:
                    return file.read()
            except (OSError, UnicodeDecodeError) as exc:
                if self._warned.get(key) != path:
                    self._warned[key] = path
                    reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
                    logger.warning(
                        "Ignoring %s_FILE: cannot read %s (%s). Using %s instead, if set.", key, path, reason, key
                    )
        return self.env[key]


class Env(environ.FileAwareEnv):
    """A :class:`environ.FileAwareEnv` that reads ``_FILE`` secrets with :class:`SecretFileMapping`."""

    ENVIRON = SecretFileMapping()


env = Env()
env.escape_proxy = True


def is_set(name: str) -> bool:
    """
    Check whether a setting is given explicitly in the environment, either directly or as a ``{name}_FILE`` secret.

    The secret file is not read, only checked: a ``_FILE`` secret that cannot be read is ignored, like by
    :class:`SecretFileMapping`.

    Parameters
    ----------
    name: str
        The name of the environment variable.

    Returns
    -------
    bool
        True if ``name`` is set to a non-empty value or ``{name}_FILE`` to a readable file. An empty variable counts as
        not set.
    """
    raw = Env.ENVIRON.env
    path = raw.get(f"{name}_FILE")
    return bool((path and os.path.isfile(path) and os.access(path, os.R_OK)) or raw.get(name))


def variable_source(name: str, environment: Collection[str]) -> str:
    """
    Tell where a variable that is set comes from: the environment of the process, or the ``.env`` file.

    Parameters
    ----------
    name: str
        The name of the environment variable.
    environment: Collection of str
        The names of the variables set before ``.env`` was read (see ``config/settings.py``).

    Returns
    -------
    str
        ``"the environment, which wins over .env"`` if ``name`` or ``{name}_FILE`` was set before ``.env`` was read,
        otherwise ``".env"``.
    """
    if name in environment or f"{name}_FILE" in environment:
        return "the environment, which wins over .env"
    return ".env"
