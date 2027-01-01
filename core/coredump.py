"""
No core dumps of the web interface.

If a process crashes, e.g. in a C library, the kernel writes its memory to a file or passes it to a program of the host.
The memory of the web interface holds passwords: those of the sign-in attempts that wait in the queue
(:mod:`core.login_queue`) and those of the databases, the MQTT broker and the SMTP server.

A limit of the size (``ulimit -c 0``) is not enough: the kernel ignores it if the dumps go to a program, and a container
cannot change where they go (``kernel.core_pattern``). So the process is marked as not dumpable, see ``prctl(2)``.
"""

import ctypes
import logging
import os

logger = logging.getLogger(__name__)

PR_SET_DUMPABLE = 4  # <linux/prctl.h>


def disable_core_dumps() -> None:
    """
    Mark this process as not dumpable, a warning is logged if that fails. Systems other than Linux have no ``prctl()``,
    they are only used for development. The mark is lost if the process executes another program, so the server itself
    has to call this.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "prctl"):
        return
    # The function takes unsigned long arguments, which ctypes would otherwise pass as int
    if libc.prctl(PR_SET_DUMPABLE, *(ctypes.c_ulong(0) for _ in range(4))) != 0:
        logger.warning("Core dumps cannot be disabled: %s", os.strerror(ctypes.get_errno()))
