"""Watchdog filesystem monitoring module for QuickBBS cache invalidation.

Example:
    from cache_watcher.watchdogmon import watchdog
    from cache_watcher.models import CacheFileMonitorEventHandler

    # Create event handler
    event_handler = CacheFileMonitorEventHandler("/path/to/albums")

    # Start monitoring
    watchdog.startup("/path/to/albums", event_handler)

    # Stop monitoring
    watchdog.stop_observer()
"""

from __future__ import annotations

import logging

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver, ObservedWatch

logger = logging.getLogger()

__version__ = "1.5"

__author__ = "Benjamin Schollnick"
__email__ = "Benjamin@schollnick.net"

__url__ = "https://github.com/bschollnick/bschollnick"
__license__ = ""


class WatchdogMonitor:
    """
    Class to monitor a directory for changes, and to call the appropriate event handler.
    In this case (QuickBBS's usage) is to monitor the albums directories and all children directories and
    files for changes.

    If any change to a file or directory is detected, that directory is marked as "dirty" and when accessed
    a rescan is performed.
    """

    __slots__ = ("current_watch", "my_event_handler", "my_observer")

    def __init__(self) -> None:
        """Initialize the watchdog monitor."""
        self.my_observer: BaseObserver | None = None
        self.my_event_handler: FileSystemEventHandler | None = None
        self.current_watch: ObservedWatch | None = None

    def startup(self, monitor_path: str, event_handler=None, force_recreate: bool = False) -> None:
        """
        Start the watchdog observer to monitor filesystem changes.

        Args:
            monitor_path: Path to monitor for filesystem changes.
            event_handler: Event handler to process filesystem events.
            force_recreate: If True, stop and recreate the observer as a periodic precaution.

        Returns:
            None
        """
        logger.info("Monitoring : %s", monitor_path)

        # If force_recreate is True, stop and recreate the observer.
        # This is a periodic precaution against accumulated internal state,
        # not a fix for a confirmed leak.
        if force_recreate and self.my_observer is not None:
            logger.debug("Force recreate requested - stopping existing observer")
            self.stop_observer()

        # If observer already exists, unschedule old handler first
        if self.my_observer is not None and self.current_watch is not None:
            logger.debug("Unscheduling existing event handler")
            self.my_observer.unschedule(self.current_watch)
            self.current_watch = None

        self.my_event_handler = event_handler
        go_recursively = True

        # Create observer if it doesn't exist OR if we just stopped it
        if self.my_observer is None:
            logger.debug("Creating new Observer instance")
            self.my_observer = Observer()
            self.my_observer.start()

        # Schedule the new handler
        self.current_watch = self.my_observer.schedule(self.my_event_handler, monitor_path, recursive=go_recursively)

    def stop_observer(self) -> None:
        """
        Stop the watchdog observer.

        Returns:
            None
        """
        if self.my_observer is not None:
            logger.debug("Stopping observer")
            try:
                # Unschedule current watch before stopping
                if self.current_watch is not None:
                    self.my_observer.unschedule(self.current_watch)
                    self.current_watch = None

                # Stop the observer's internal threads
                self.my_observer.stop()
                # Wait for threads to complete (with timeout to prevent hanging)
                self.my_observer.join(timeout=5.0)

                # Check if join timed out
                if self.my_observer.is_alive():
                    logger.warning("Observer threads did not stop within timeout")

                # Clear the observer reference to allow garbage collection
                self.my_observer = None
                self.my_event_handler = None
                logger.debug("Observer stopped and cleaned up")

            # watchdog documents no exception types for unscheduling or stopping
            # the platform observer; the references below are cleared either way.
            except Exception as e:  # pylint: disable=broad-exception-caught
                logger.error("Error stopping observer: %s", e, exc_info=True)
                # Still clear references even if stop failed
                self.my_observer = None
                self.my_event_handler = None
                self.current_watch = None


watchdog = WatchdogMonitor()
