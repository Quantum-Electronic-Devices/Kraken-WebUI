"""
The reloader of ``python manage.py serve --reload`` with ``watchfiles``, see :mod:`core.reload`.

uvicorn's reloader waits for the changes below the watched directories. The ``.env`` file needs a second watcher, of
the project directory without the directories in it. Each watcher blocks while it waits, so each has its thread, which
passes the changes to the reloader.
"""

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from queue import SimpleQueue
from socket import socket

from uvicorn import Config
from uvicorn.supervisors.watchfilesreload import WatchFilesReload
from watchfiles import Change, watch

Changes = set[tuple[Change, str]]


class WatchEnvReload(WatchFilesReload):
    """
    uvicorn's reloader with ``watchfiles``, which also restarts the server when the ``.env`` file is changed, created
    or deleted.

    Parameters
    ----------
    config: uvicorn.Config
        The configuration of the server, with the watched directories.
    target: callable
        Runs the server in its process, with the sockets.
    sockets: list of socket
        The sockets the server listens on.
    env_file: Path
        The ``.env`` file. It may not exist (yet): its directory is watched.
    """

    def __init__(
        self, config: Config, target: Callable[[list[socket] | None], None], sockets: list[socket], env_file: Path
    ) -> None:
        super().__init__(config, target, sockets)
        self.env_file = env_file
        # Not the file itself: an editor may replace it with a new file, and it may not exist
        self.env_watcher = watch(
            env_file.parent,
            watch_filter=lambda _change, path: Path(path) == env_file,
            stop_event=self.should_exit,
            recursive=False,
            ignore_permission_denied=True,
        )
        # The changes seen by the watchers. None: a watcher has stopped, because the reloader is told to exit
        self.changes: SimpleQueue[Changes | None] = SimpleQueue()

    def startup(self) -> None:
        """Start the server and the threads of the watchers."""
        super().startup()
        for watcher in (self.watcher, self.env_watcher):
            threading.Thread(target=self.forward, args=(watcher,), daemon=True).start()

    def forward(self, watcher: Iterator[Changes]) -> None:
        """Pass the changes of a watcher to :meth:`should_restart`, until the watcher stops. Runs in a thread."""
        for changes in watcher:
            self.changes.put(changes)
        self.changes.put(None)

    def should_restart(self) -> list[Path] | None:
        """
        Wait for the next changes.

        Returns
        -------
        list of Path
            The changed files that need a restart: the ``.env`` file and the files uvicorn restarts for. Empty if
            none of the changes needs one.

        Raises
        ------
        StopIteration
            If the reloader is told to exit.
        """
        self.pause()
        changes = self.changes.get()
        if changes is None:
            raise StopIteration
        paths = {Path(path) for _, path in changes}
        return sorted(path for path in paths if path == self.env_file or self.watch_filter(path))
