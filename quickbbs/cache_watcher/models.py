"""Cache Watcher Models for QuickBBS.

Provides filesystem monitoring and cache invalidation for the QuickBBS gallery application.
Uses Watchdog to monitor the albums directory for changes and automatically invalidates
affected cache entries to ensure data consistency.

Key Components:
    - WatchdogManager: Manages the watchdog process with automatic restarts every 4 hours
    - CacheFileMonitorEventHandler: Batches filesystem events for efficient processing
    - CacheStatisticsTracking: Database model for cache hit/miss statistic snapshots

Invalidation state itself lives on DirectoryIndex (cache_invalidated /
cache_lastscan fields); the handlers here call DirectoryIndex.invalidate_caches()
to flip it.

The system buffers events for 5 seconds before processing.

NOTE: macOS FSEvents can send several waves of events for one file
operation, so a single change may invalidate more than once. Cache
invalidation is idempotent, so this is harmless.
"""

from __future__ import annotations

import logging
import os
import pathlib
import threading
import time

from django.conf import settings
from django.db import close_old_connections, models
from django.db.utils import DatabaseError
from watchdog.events import FileSystemEvent, FileSystemEventHandler

from cache_watcher.watchdogmon import watchdog
from quickbbs.common import get_dir_sha
from quickbbs.models import DirectoryIndex

# Configure logging
logger = logging.getLogger(__name__)


class LockFreeEventBuffer:
    """
    Thread-safe event buffer for file system events with deduplication at insert.

    Paths are stored in a set, so duplicate events for the same directory
    occupy a single slot. **The max_size cap therefore applies to UNIQUE
    directories.**

    IMPORTANT - Threading.Lock Usage:
    This class MUST use threading.RLock (not asyncio.Lock) because:
    1. Watchdog library runs filesystem monitoring in separate OS threads
    2. Event handlers (on_created, on_modified, etc.) are called from Watchdog's threads
    3. These OS threads exist outside the asyncio event loop
    4. threading.Lock protects shared state between multiple OS threads
    5. asyncio.Lock only works within a single asyncio event loop

    Do NOT convert to asyncio.Lock - it will break Watchdog integration.
    """

    __slots__ = ("_events", "_lock", "_max_size")

    def __init__(self, max_size: int = 500):
        """
        Args:
            max_size: Maximum number of unique directories to buffer before auto-cleanup
        """
        # Deduplicated set of directory paths with pending events
        self._events: set[str] = set()
        # RLock allows recursive locking if needed
        # MUST be threading.RLock (see class docstring for why)
        self._lock = threading.RLock()
        self._max_size = max_size

    def add_event(self, dirpath: str) -> None:
        """
        Add directory path to event buffer (deduplicated).

        Args:
            dirpath: Directory path that had file system changes
        """
        with self._lock:
            self._events.add(dirpath)

            # Safety valve: with insert-time dedup this should realistically
            # never trigger (it requires >max_size *unique* directories in one
            # debounce window). If it does, drop arbitrary entries and say so.
            if len(self._events) > self._max_size:
                cleanup_target = int(self._max_size * 0.5)  # Keep 50% of max size
                dropped = len(self._events) - cleanup_target
                while len(self._events) > cleanup_target:
                    self._events.pop()
                logger.warning(
                    "Event buffer overflow: dropped %d directory invalidation events (max_size=%d)",
                    dropped,
                    self._max_size,
                )

    def get_events_to_process(self) -> set[str]:
        """
        Get unique directory paths and clear buffer.

        Returns:
            Set of unique directory paths that need cache invalidation
        """
        with self._lock:
            if not self._events:
                return set()

            unique_paths = self._events
            self._events = set()
            return unique_paths

    def size(self) -> int:
        """Get current buffer size."""
        with self._lock:
            return len(self._events)

    def clear(self) -> None:
        """Clear all buffered events.

        Used during watchdog restarts to prevent stale events from
        being processed after the restart.
        """
        with self._lock:
            logger.debug("Clearing event buffer (%d events)", len(self._events))
            self._events.clear()


# ============================================================================
# MODULE-LEVEL GLOBAL STATE
# ============================================================================
# The following globals are intentionally module-scoped and thread-safe:
#
# 1. optimized_event_buffer: event buffer for batch processing
#    - Thread-safe via LockFreeEventBuffer, which takes a threading.RLock on every call
#    - Global scope required because watchdog event handlers need shared access
#    - Survives watchdog restarts to prevent event loss
#
# 2. processing_semaphore: Serializes cache invalidation operations
#    - MUST be threading.Semaphore (not asyncio.Lock) - watchdog uses OS threads
#    - Acts as mutex (Semaphore(1)) to prevent concurrent cache invalidation
#    - Shared across all handler instances in this process; it does not coordinate processes
#    - Acquired non-blocking: a caller that finds it held skips its run
#
# Threading Model:
#    - Watchdog observer runs in separate OS threads (not asyncio event loop)
#    - Event handlers are called from watchdog threads
#    - Must use threading primitives (not asyncio) for synchronization
#
# Lifecycle:
#    - Initialized on module import (Django app startup)
#    - Persists for application lifetime
#    - Cleaned up on Django shutdown (atexit handlers)
# ============================================================================

# Global event buffer for batch processing (optimized lock-free version)
optimized_event_buffer = LockFreeEventBuffer()

# Event processing configuration - sourced from quickbbs_settings
EVENT_PROCESSING_DELAY = settings.EVENT_PROCESSING_DELAY
WATCHDOG_RESTART_INTERVAL = settings.WATCHDOG_RESTART_INTERVAL

# Global processing semaphore - ensures serialized cache invalidation
# MUST use threading.Semaphore - accessed by watchdog threads (OS threads, not asyncio)
processing_semaphore = threading.Semaphore(1)


class WatchdogManager:
    """
    Manages periodic restart of the watchdog process.

    IMPORTANT - Threading.Lock Usage:
    This class MUST use threading.Lock (not asyncio.Lock) because:
    1. Uses threading.Timer for scheduled restarts (runs in OS threads)
    2. Watchdog observer runs in separate OS threads
    3. Lock protects state accessed from timer callbacks and watchdog threads
    4. These threads exist outside any asyncio event loop

    Do NOT convert to asyncio.Lock - it will break timer-based restarts.
    """

    __slots__ = ("event_handler", "is_running", "lock", "monitor_path", "restart_timer")

    def __init__(self) -> None:
        """Initialize the manager with no timer or handler running yet."""
        self.restart_timer: threading.Timer | None = None
        # MUST be threading.Lock (see class docstring for why)
        self.lock = threading.Lock()
        self.monitor_path = os.path.join(settings.ALBUMS_PATH, "albums")
        self.event_handler: CacheFileMonitorEventHandler | None = None
        self.is_running = False

    def start(self, force_recreate: bool = False) -> None:
        """Start the watchdog with periodic restart capability.

        Args:
            force_recreate: If True, recreate the observer as a periodic precaution
        """
        with self.lock:
            if not self.is_running:
                logger.debug("Starting watchdog...")
                self.event_handler = CacheFileMonitorEventHandler()
                try:
                    watchdog.startup(
                        monitor_path=self.monitor_path,
                        event_handler=self.event_handler,
                        force_recreate=force_recreate,
                    )
                    self.is_running = True
                    logger.info("Watchdog started monitoring: %s", self.monitor_path)
                    # Always schedule restart when we start successfully
                    logger.debug("Scheduling restart timer...")
                    self._schedule_restart()
                except Exception as e:
                    # Broad exception catch is intentional - watchdog can raise various exceptions
                    # (OSError, RuntimeError, etc.) and we want to catch all startup failures
                    logger.error("Failed to start watchdog: %s", e, exc_info=True)
                    raise
            else:
                logger.info("Watchdog already running")

    def stop(self) -> None:
        """Stop the watchdog but don't cancel restart timer during restart process."""
        with self.lock:
            if self.is_running:
                try:
                    # Clean up the event handler before stopping
                    if self.event_handler:
                        logger.debug("Cleaning up event handler before stop")
                        self.event_handler.cleanup()

                    # Use stop_observer() instead of shutdown() to avoid sys.exit()
                    watchdog.stop_observer()
                    self.event_handler = None
                    self.is_running = False
                    logger.info("Watchdog stopped")
                # watchdog documents no exception types for stopping an observer;
                # one escaping here would stop cache invalidation silently.
                except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                    logger.error("Error stopping watchdog: %s", e)

    def shutdown(self) -> None:
        """Complete shutdown - stop watchdog and cancel restart timer."""
        with self.lock:
            if self.restart_timer:
                self.restart_timer.cancel()
                self.restart_timer = None

            if self.is_running:
                try:
                    # Clean up the event handler before shutdown
                    if self.event_handler:
                        self.event_handler.cleanup()

                    watchdog.shutdown()
                    self.event_handler = None
                    self.is_running = False
                    logger.info("Watchdog completely shut down")
                # watchdog documents no exception types for stopping an observer;
                # one escaping here would stop cache invalidation silently.
                except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                    logger.error("Error stopping watchdog: %s", e)

    def _process_pending_events(self) -> None:
        """Process any pending events in the buffer before restart.

        This ensures we don't lose filesystem events during the restart process.
        """
        # Check buffer size before attempting to acquire semaphore
        buffer_size = optimized_event_buffer.size()
        if buffer_size == 0:
            logger.debug("No pending events to process before restart")
            return

        logger.info("Processing %d pending events before restart", buffer_size)

        # Try to acquire the semaphore with blocking
        # Use non-blocking to check if another thread is already processing
        # Non-blocking, so `with` cannot be used; the finally below releases it.
        if not processing_semaphore.acquire(blocking=False):  # pylint: disable=consider-using-with
            logger.warning("Could not acquire processing lock - another thread is processing events")
            return

        try:
            paths_to_process = optimized_event_buffer.get_events_to_process()
            if paths_to_process:
                logger.info("Processing %d unique directory changes before restart", len(paths_to_process))
                _apply_directory_changes(paths_to_process, log_prefix="[Restart]")
                logger.info("Successfully processed pending events before restart")

        except (RuntimeError, DatabaseError, OSError, AttributeError) as e:
            logger.error("Error processing pending events before restart: %s", e)
        finally:
            processing_semaphore.release()
            close_old_connections()

    def restart(self) -> None:
        """Restart the watchdog process and schedule the next restart."""
        logger.info("Performing scheduled watchdog restart")
        restart_successful = False

        try:
            logger.debug("Calling stop()...")
            self.stop()

            # Process any pending events before clearing the buffer
            # This ensures we don't lose filesystem events during restart
            logger.debug("Processing pending events before restart...")
            self._process_pending_events()

            # Clear the event buffer after processing
            logger.debug("Clearing event buffer...")
            optimized_event_buffer.clear()

            logger.debug("Stop() completed, waiting 1 second...")
            time.sleep(1)  # Brief pause to ensure clean shutdown
            logger.debug("Calling start() with force_recreate=True...")
            # force_recreate=True as a periodic precaution, on the theory that a
            # long-running Observer could accumulate state; no leak has actually
            # been confirmed in the Observer itself.
            self.start(force_recreate=True)
            restart_successful = True
            logger.info("Watchdog restart completed successfully")
        # Runs on the restart timer's thread; whatever fails, the next restart
        # must still be scheduled below.
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.error("Error during watchdog restart: %s", e, exc_info=True)

        # Always try to schedule next restart, even if this restart failed
        if not restart_successful:
            logger.warning("Restart failed, manually scheduling next restart attempt")
            with self.lock:
                self._schedule_restart()

    def _schedule_restart(self) -> None:
        """Schedule the next restart - must be called while holding self.lock."""
        try:
            # Cancel existing timer if it exists
            if self.restart_timer:
                was_alive = self.restart_timer.is_alive()
                self.restart_timer.cancel()
                logger.debug("Cancelled existing restart timer (was_alive: %s)", was_alive)
                self.restart_timer = None

            # Create new timer
            self.restart_timer = threading.Timer(WATCHDOG_RESTART_INTERVAL, self.restart)
            self.restart_timer.daemon = True
            self.restart_timer.start()

            # Verify timer started successfully
            if self.restart_timer.is_alive():
                logger.info("✓ Next watchdog restart scheduled in %.1f hours", WATCHDOG_RESTART_INTERVAL / 3600)
                logger.debug("Timer object: %s, thread name: %s", self.restart_timer, self.restart_timer.name)
            else:
                logger.error("⚠ Timer failed to start!")

        # threading.Timer documents no failure modes; a failure here must not
        # propagate into the caller's locked section.
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.error("Error scheduling restart: %s", e, exc_info=True)


# Global watchdog manager instance
watchdog_manager = WatchdogManager()


class CacheFileMonitorEventHandler(FileSystemEventHandler):
    """
    Event Handler for the Watchdog Monitor for QuickBBS, optimized to batch process events.

    IMPORTANT - Threading.Lock Usage:
    This class MUST use threading.Lock (not asyncio.Lock) because:
    1. Event handlers (on_created, on_modified, etc.) are called from Watchdog's OS threads
    2. Uses threading.Timer for delayed event processing (runs in OS threads)
    3. Lock protects timer state accessed from both event handler and timer threads
    4. Watchdog library operates entirely outside the asyncio event loop

    Do NOT convert to asyncio.Lock - event handlers are called from OS threads.
    """

    def __init__(self) -> None:
        """Initialize the event handler with no pending timer."""
        super().__init__()
        self.event_timer: threading.Timer | None = None
        # MUST be threading.Lock (see class docstring for why)
        self.timer_lock = threading.Lock()
        # Timer generation counter - incremented each time a new timer is created
        # Used to prevent old timers from processing if they fire after being cancelled
        self.timer_generation = 0
        # Instance ID for debugging - helps track which handler is processing
        self.instance_id = id(self)

    def cleanup(self) -> None:
        """
        Clean up resources before disposing of this handler instance.

        Cancels any pending timers to prevent them from executing after
        the handler is replaced, avoiding stray timers left running past a
        watchdog restart.
        """
        with self.timer_lock:
            if self.event_timer is not None:
                logger.debug("Cleaning up event handler %s - cancelling pending timer", self.instance_id)
                self.event_timer.cancel()
                self.event_timer = None
                # Increment generation to invalidate any timers that might still fire
                self.timer_generation += 1

    def on_created(self, event: FileSystemEvent) -> None:
        """Handle file/directory creation events."""
        self._buffer_event(event)

    def on_deleted(self, event: FileSystemEvent) -> None:
        """Handle file/directory deletion events."""
        self._buffer_event(event)

    def on_modified(self, event: FileSystemEvent) -> None:
        """Handle file/directory modification events."""
        self._buffer_event(event)

    def on_moved(self, event: FileSystemEvent) -> None:
        """Handle file/directory move events."""
        self._buffer_event(event)

    def _buffer_event(self, event: FileSystemEvent) -> None:
        """Buffer events to process them in batches.

        DEBOUNCE: Only creates a new timer if one isn't already running, so that
        repeated events for the same directory during heavy file activity (e.g.,
        copying thousands of files) are bundled into a single processing run
        instead of triggering a separate one per event.

        """
        try:
            src_path = os.path.normpath(os.fsdecode(event.src_path))
            dirpath = src_path if event.is_directory else str(pathlib.Path(src_path).parent)

            # Add event to lock-free buffer
            optimized_event_buffer.add_event(dirpath)

            # Only create timer if one doesn't already exist
            with self.timer_lock:
                # Check if timer exists - if so, let it handle all buffered events
                # Don't create a new one for every single filesystem event
                # NOTE: Don't check is_alive() - timer thread completes when it fires,
                # even though processing is still ongoing. Only check if None.
                if self.event_timer is None:
                    self._start_timer()
                # else: Timer exists - it picks the event up when it fires, or _finish_timer() starts another

        # Runs on watchdog's observer thread: an exception escaping it would
        # stop event delivery for the rest of the process.
        except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            logger.error("Error buffering event %s: %s", event.src_path, e)

    def _start_timer(self) -> None:
        """Start the timer for the next processing run. The caller holds timer_lock."""
        self.timer_generation += 1
        current_generation = self.timer_generation
        self.event_timer = threading.Timer(EVENT_PROCESSING_DELAY, lambda: self._process_buffered_events(current_generation))
        self.event_timer.daemon = True
        self.event_timer.start()

    def _finish_timer(self, expected_generation: int) -> None:
        """Release this run's timer, and start another if events arrived during the run."""
        with self.timer_lock:
            if expected_generation != self.timer_generation:
                return
            self.event_timer = None
            if optimized_event_buffer.size():
                self._start_timer()

    def _process_buffered_events(self, expected_generation: int) -> None:
        """Process all buffered events at once.

        This method runs in a background thread from the watchdog system.

        Uses both a generation counter and a global semaphore to prevent duplicate processing:
        - Generation counter prevents old timers from processing after being superseded
        - Semaphore ensures only one thread processes at a time across all handler instances

        Args:
            expected_generation: The timer generation this callback belongs to.
                                If it doesn't match current generation, this timer was superseded.
        """
        # Check if this timer has been superseded by a newer one
        with self.timer_lock:
            if expected_generation != self.timer_generation:
                return
            # DON'T clear timer yet - keep it to prevent new timer creation during processing
            # Will clear after processing completes

        # Try to acquire the global semaphore without blocking
        # If we can't acquire it, another thread is already processing
        # Non-blocking, so `with` cannot be used; the finally below releases it.
        if not processing_semaphore.acquire(blocking=False):  # pylint: disable=consider-using-with
            # Another thread is processing - release our timer and exit
            self._finish_timer(expected_generation)
            return

        try:
            paths_to_process = optimized_event_buffer.get_events_to_process()
            if paths_to_process:
                logger.info("[Gen %d] Processing %d buffered directory changes", expected_generation, len(paths_to_process))
                _apply_directory_changes(paths_to_process, log_prefix=f"[Gen {expected_generation}]")

        except (RuntimeError, DatabaseError, OSError, AttributeError) as e:
            logger.error("Error processing buffered events: %s", e)
        finally:
            # Release the global semaphore to allow next processing run
            processing_semaphore.release()
            # The timer reference is kept until here, so that no second timer
            # starts during processing.
            self._finish_timer(expected_generation)
            # Watchdog runs in background thread - must close connections
            close_old_connections()


def _apply_directory_changes(paths: set[str], *, log_prefix: str) -> None:
    """Invalidate the DirectoryIndex rows for changed paths, and add rows for new directories.

    A path with no DirectoryIndex row that is a directory on disk is added with
    `DirectoryIndex.add_directory` (born invalidated), and its parent is
    invalidated so the parent's subdirectory list is rescanned.
    """
    path_to_sha = {path: get_dir_sha(path) for path in paths}
    index_dirs = list(DirectoryIndex.objects.filter(dir_fqpn_sha256__in=path_to_sha.values()).only("dir_fqpn_sha256", "id", "fqpndirectory"))
    if index_dirs:
        # Runs on a watchdog or timer thread, never inside the ASGI event loop.
        DirectoryIndex.invalidate_caches(index_dirs)

    found_shas = {directory.dir_fqpn_sha256 for directory in index_dirs}
    new_paths = [path for path, sha in path_to_sha.items() if sha not in found_shas and os.path.isdir(path)]
    if not new_paths:
        return
    logger.info("%s Found %d new directories not in DirectoryIndex, creating placeholders: %s", log_prefix, len(new_paths), new_paths[:5])

    parents: dict[int, DirectoryIndex] = {}
    created = 0
    for path in new_paths:
        success, directory = DirectoryIndex.add_directory(path)
        if not (success and directory):
            continue
        created += 1
        logger.debug("Created DirectoryIndex placeholder for: %s", path)
        if directory.parent_directory:
            parents[directory.parent_directory.pk] = directory.parent_directory

    if created:
        logger.info("%s Created %d DirectoryIndex placeholders (born invalidated)", log_prefix, created)
    if parents:
        logger.info("%s Invalidating %d parent directories for new subdirectories", log_prefix, len(parents))
        DirectoryIndex.invalidate_caches(list(parents.values()))


class CacheStatisticsTracking(models.Model):
    """
    Periodic snapshot of MonitoredLRUCache hit/miss statistics.

    One row per cache name, written by snapshot_cache_statistics() (called from the
    gallery view when CACHE_MONITORING is on, at most once per SNAPSHOT_MIN_INTERVAL).
    Rows for caches no longer registered are deleted at startup by
    reconcile_cache_statistics_rows().

    Table name: cache_statistics_tracking
    """

    cache_name = models.CharField(max_length=100, unique=True, db_index=True)
    hits = models.BigIntegerField(default=0)
    misses = models.BigIntegerField(default=0)
    current_size = models.IntegerField(default=0)
    max_size = models.IntegerField(default=0)
    last_snapshot_at = models.DateTimeField(auto_now=True)
    last_reset_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        """Model metadata: maps this model to the cache_statistics_tracking table."""

        db_table = "cache_statistics_tracking"

    def __str__(self) -> str:
        """Return string representation showing cache name and hit rate."""
        total = self.hits + self.misses
        rate = f"{self.hits / total * 100:.1f}%" if total > 0 else "n/a"
        return f"{self.cache_name}: {rate} hit rate ({self.hits}h/{self.misses}m)"

    @property
    def hit_rate(self) -> float:
        """
        Return hit rate as a percentage (0.0–100.0).

        Returns:
            Float percentage, or 0.0 if no requests recorded.
        """
        total = self.hits + self.misses
        return (self.hits / total * 100) if total > 0 else 0.0
