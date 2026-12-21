"""
The reloaders of ``python manage.py serve --reload``: those of uvicorn, which also restart the server when the
``.env`` file changes.

The settings are read once, when the server starts (see :mod:`config.env_models`), so a change of ``.env`` needs a
restart like a change of the code. uvicorn only watches directories, with everything below them, and the directory of
``.env`` is the project directory, which may hold a virtual environment, ``node_modules`` or the data directory (see
:mod:`core.management.commands.serve`). So the file is watched next to the directories of uvicorn:

* :class:`core.watchreload.WatchEnvReload`, if ``watchfiles`` is installed: it waits for the change notifications of
  the operating system for the project directory itself, without the directories in it.
* :class:`StatEnvReload` otherwise: uvicorn's fallback reloader, which compares the modification times of the Python
  files four times a second, with the ``.env`` file as one more file.

This module needs uvicorn, so it is imported by the command only.
"""

from collections.abc import Callable, Iterator
from pathlib import Path
from socket import socket

from uvicorn import Config
from uvicorn.supervisors.basereload import BaseReload
from uvicorn.supervisors.statreload import StatReload

Target = Callable[[list[socket] | None], None]


class StatEnvReload(StatReload):
    """
    uvicorn's reloader without ``watchfiles``, which also restarts the server when the ``.env`` file is changed.

    Parameters
    ----------
    config: uvicorn.Config
        The configuration of the server, with the watched directories.
    target: callable
        Runs the server in its process, with the sockets.
    sockets: list of socket
        The sockets the server listens on.
    env_file: Path
        The ``.env`` file.
    """

    def __init__(self, config: Config, target: Target, sockets: list[socket], env_file: Path) -> None:
        super().__init__(config, target, sockets)
        self.env_file = env_file

    def iter_py_files(self) -> Iterator[Path]:
        """Yield the watched files: the Python files of the watched directories and the ``.env`` file."""
        yield from super().iter_py_files()
        yield self.env_file


def env_reloader(config: Config, target: Target, sockets: list[socket], env_file: Path) -> BaseReload:
    """
    Create the reloader that restarts the server when the code or the ``.env`` file changes.

    Parameters
    ----------
    config: uvicorn.Config
        The configuration of the server, with the watched directories.
    target: callable
        Runs the server in its process, with the sockets.
    sockets: list of socket
        The sockets the server listens on.
    env_file: Path
        The ``.env`` file. It may not exist (yet).

    Returns
    -------
    BaseReload
        :class:`core.watchreload.WatchEnvReload` if ``watchfiles`` is installed, :class:`StatEnvReload` otherwise.
        Call its ``run()``.
    """
    try:
        from core.watchreload import WatchEnvReload  # pylint: disable=import-outside-toplevel
    except ImportError:
        return StatEnvReload(config, target, sockets, env_file)
    return WatchEnvReload(config, target, sockets, env_file)
