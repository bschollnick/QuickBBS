"""Start the filesystem watcher in one process per production server, and stop a server that cannot get it."""

from __future__ import annotations

import logging
import multiprocessing
import os
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from typing import TextIO

from django.conf import settings
from django.core.files import locks

from cache_watcher.exceptions import WatcherTimeout

logger = logging.getLogger(__name__)

WATCHDOG_LOCK_PATH = os.path.join("/tmp" if os.name == "posix" else tempfile.gettempdir(), "quickbbs_watchdog.lock")


def server_pid() -> int:
    """Return the PID of the process that manages this server's workers, or this process's own PID if it has none."""
    parent = multiprocessing.parent_process()
    if parent is not None and parent.pid is not None:
        return parent.pid  # granian, hypercorn and uvicorn start workers with multiprocessing.
    if os.path.basename(sys.argv[0]) == "gunicorn":
        return os.getppid()  # gunicorn forks its workers.
    return os.getpid()


class WatcherStartup:
    """
    Take the watcher lock and start the watcher, retrying while another server holds the lock.

    The operating system releases the lock when the holder exits. The lock file
    is never deleted: a process could then lock the deleted file while another
    locks its replacement, and both would run a watcher. The holder's PID and
    its server's PID are in a second file beside it, because Windows lets no
    other process read a locked file.
    """

    def __init__(self, start_watcher: Callable[[], None], lock_path: str = WATCHDOG_LOCK_PATH) -> None:
        """
        Args:
            start_watcher: Starts the watcher; raises RuntimeError or OSError when it cannot.
            lock_path: The lock file shared by every server on this machine.
        """
        self._start_watcher = start_watcher
        self._lock_path = lock_path
        self._holder_path = f"{lock_path}.holder"
        # Held open for the life of the process: closing it releases the lock.
        self._lock_file: TextIO | None = None

    def run(self) -> None:
        """Try once, and continue on a background thread if that fails. Returns without waiting."""
        if not self.attempt():
            threading.Thread(target=self._retry_or_stop_server, name="watcher-startup", daemon=True).start()

    def attempt(self) -> bool:
        """
        Try to start the watcher in this process.

        Returns:
            True if this server now has a watcher, in this process or in
            another of its workers.
        """
        if self._lock_file is None and not self._take_lock():
            if self._holder_server_pid() == server_pid():
                logger.info("Watchdog already running in another worker (PID %s) - skipping", os.getpid())
                return True
            logger.warning("Another server holds the watchdog lock %s", self._lock_path)
            return False
        try:
            self._start_watcher()
        except (RuntimeError, OSError) as e:
            logger.error("Failed to start watchdog manager: %s", e, exc_info=True)
            return False
        logger.info("Watchdog filesystem monitor started (PID %s, production_server)", os.getpid())
        return True

    def keep_trying(self) -> None:
        """
        Try again every WATCHER_RETRY_INTERVAL seconds until the server has a watcher.

        Raises:
            WatcherTimeout: If it has none after WATCHER_STARTUP_TIMEOUT seconds.
        """
        deadline = time.monotonic() + settings.WATCHER_STARTUP_TIMEOUT
        while (remaining := deadline - time.monotonic()) > 0:
            logger.warning("No filesystem watcher yet; trying again in %.0f seconds", min(settings.WATCHER_RETRY_INTERVAL, remaining))
            time.sleep(min(settings.WATCHER_RETRY_INTERVAL, remaining))
            if self.attempt():
                return
        raise WatcherTimeout(f"No filesystem watcher after {settings.WATCHER_STARTUP_TIMEOUT / 60:.0f} minutes")

    def _retry_or_stop_server(self) -> None:
        """Run keep_trying(); on WatcherTimeout, log it, stop the whole server and re-raise."""
        try:
            self.keep_trying()
        except WatcherTimeout:
            logger.critical("Stopping the server: it has no filesystem watcher", exc_info=True)
            try:
                os.kill(server_pid(), signal.SIGTERM)
            except OSError:
                # No such process: Windows raises OSError, other systems its ProcessLookupError subclass.
                os.kill(os.getpid(), signal.SIGTERM)
            raise

    def _take_lock(self) -> bool:
        """Take the lock and record this process as its holder; return False if it is held or cannot be opened."""
        lock_file: TextIO | None = None
        try:
            lock_file = open(self._lock_path, "a", encoding="utf-8")  # pylint: disable=consider-using-with
            if not locks.lock(lock_file, locks.LOCK_EX | locks.LOCK_NB):
                raise BlockingIOError(f"{self._lock_path} is locked by another process")
            with open(self._holder_path, "w", encoding="utf-8") as holder_file:
                holder_file.write(f"{os.getpid()} {server_pid()}\n")
        except OSError as e:
            logger.debug("Watchdog lock not acquired: %s", e)
            if lock_file is not None:
                lock_file.close()
            return False
        self._lock_file = lock_file
        logger.info("Acquired watchdog lock (PID %s) - production server worker", os.getpid())
        return True

    def _holder_server_pid(self) -> int | None:
        """Return the server PID the lock's holder recorded, or None if there is no record."""
        try:
            with open(self._holder_path, encoding="utf-8") as holder_file:
                return int(holder_file.read().split()[1])
        except (OSError, ValueError, IndexError):
            return None
