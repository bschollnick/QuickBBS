"""Django AppConfig for cache_watcher: starts the filesystem watchdog in serving processes."""

from __future__ import annotations

import logging
import os
import sys

from django.apps import AppConfig

from cache_watcher.startup import WatcherStartup
from quickbbs.server_role import server_role

logger = logging.getLogger(__name__)


class CacheWatcherConfig(AppConfig):
    """Django AppConfig for cache_watcher: starts the watchdog in one process per server."""

    name = "cache_watcher"
    label = "CacheWatcher"
    # Referenced for the life of the process, because it holds the watchdog lock.
    _watcher_startup: WatcherStartup | None = None

    def ready(self) -> None:
        """Start the watchdog manager if this process should own it.

        Management commands and a dev server's reloader parent skip it. A dev
        server's reloader child starts it directly. Production workers
        (gunicorn/uvicorn/hypercorn) each call `ready()`, and WatcherStartup
        picks the one that starts it.
        """
        # Deferred import: models cannot be imported at module level of apps.py
        # (the app registry is not ready yet); the watchdog_manager singleton
        # lives in cache_watcher.models.
        import cache_watcher.models  # pylint: disable=import-outside-toplevel

        role = server_role()
        if role == "not_a_server":
            logger.debug("Skipping watchdog startup: %s is not a serving process", sys.argv[1:2] or sys.argv[0])
            return
        if role == "production_server":
            self._watcher_startup = WatcherStartup(cache_watcher.models.watchdog_manager.start)
            self._watcher_startup.run()
            return

        try:
            cache_watcher.models.watchdog_manager.start()
            logger.info("Watchdog filesystem monitor started (PID %s, %s)", os.getpid(), role)
        except (RuntimeError, OSError) as e:
            logger.error("Failed to start watchdog manager: %s", e, exc_info=True)
