"""
Reading the configuration from environment variables with django-environ.

The variable names follow the Kraken sensor daemon, so that both containers can share one environment file. Secrets
can either be passed directly or, following the Docker secrets convention, as a file whose path is given in the
variable with the suffix ``_FILE``, e.g. ``CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/db_password``.
:class:`environ.FileAwareEnv` handles both; values are parsed with its casts (``env.bool``, ``env.int``,
``env.float``, ``env.list`` and ``env(..., cast=...)``).

Two settings differ from the django-environ defaults:

* Files are not cached, so the settings page always reflects the current environment.
* ``escape_proxy`` is on. A value starting with ``$`` refers to another variable (``MQTT_HOST=$BROKER``); write
  ``\\$`` for a literal dollar sign at the start, e.g. a password ``\\$ecret``.
"""

from collections.abc import Collection

import environ
from environ.fileaware_mapping import FileAwareMapping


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


class Env(environ.FileAwareEnv):
    """A :class:`environ.FileAwareEnv` that does not cache the contents of ``_FILE`` secrets."""

    ENVIRON = FileAwareMapping(cache=False)


env = Env()
env.escape_proxy = True


def is_set(name: str) -> bool:
    """
    Check whether a setting is given explicitly in the environment, either directly or as a ``{name}_FILE`` secret.

    The secret file is not read: a setting with a broken file path still counts as set (and fails loudly when used).

    Parameters
    ----------
    name: str
        The name of the environment variable.

    Returns
    -------
    bool
        True if ``name`` or ``{name}_FILE`` is set to a non-empty value. An empty variable counts as not set.
    """
    raw = Env.ENVIRON.env
    return bool(raw.get(f"{name}_FILE") or raw.get(name))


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
