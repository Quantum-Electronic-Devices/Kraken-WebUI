"""
Helpers to read the configuration from environment variables.

The variable names follow the Kraken sensor daemon, so that both containers can share one environment file. Secrets
can either be passed directly or, following the Docker secrets convention, as a file whose path is given in the
variable with the suffix ``_FILE``, e.g. ``SENSORS_DATABASE_PASSWORD_FILE=/run/secrets/db_password``.
"""

import os
from pathlib import Path

TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def env_bool(name: str, default: bool) -> bool:
    """Read a boolean environment variable with a fallback default."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in TRUE_VALUES


def env_list(name: str, default: str) -> list[str]:
    """Read a comma separated list from an environment variable. Empty entries are dropped."""
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def env_is_set(name: str) -> bool:
    """
    Check whether a setting is given explicitly in the environment, either directly or as a ``{name}_FILE`` secret.

    Parameters
    ----------
    name: str
        The name of the environment variable.

    Returns
    -------
    bool
        True if ``name`` or ``{name}_FILE`` is set to a non-empty value. An empty variable counts as not set.
    """
    return bool(os.getenv(f"{name}_FILE") or os.getenv(name))


def load_secret(name: str, default: str | None = None) -> str | None:
    """
    Load a sensitive value either from the file named by ``{name}_FILE`` or from the variable ``name`` itself.

    Parameters
    ----------
    name: str
        The name of the environment variable.
    default: str or None
        The value returned if neither variable is set.

    Returns
    -------
    str or None
        The secret. A trailing newline of a secret file is removed.
    """
    secret_file = os.getenv(f"{name}_FILE")
    if secret_file:
        return Path(secret_file).read_text(encoding="utf-8").rstrip("\n")
    return os.getenv(name, default)
