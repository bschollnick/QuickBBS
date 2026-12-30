# cache_watcher — Exception Taxonomy

**Date Created:** 2026-08-07  
**Last Updated:** 2026-12-29  
**Last Reviewed:** 2026-09-25

**Companion to:** [`cache_watcher_design.md`](cache_watcher_design.md)
**Author:** Benjamin Schollnick

---

## What this is

`cache_watcher` defines one exception, `WatcherTimeout` (`cache_watcher/exceptions.py`).
This document lists it and every standard exception the app catches or raises on purpose,
in `cache_watcher/apps.py`, `cache_watcher/startup.py`, `cache_watcher/models.py` and
`cache_watcher/watchdogmon.py`. The catches fall into
three groups: electing the one worker process that runs the watchdog, broad catches
around the third-party `watchdog` library (which documents no exception types), and
database errors while applying buffered filesystem events. `admin.py` and the
`clear_cache` management command catch nothing.

---

## Startup: electing one worker to run the watchdog

[`CacheWatcherConfig.ready()`](cache_watcher_design.md#ready) starts the watchdog directly
in the development server and through `WatcherStartup` (`startup.py`) in production workers:

- **`WatcherTimeout`** — raised by `WatcherStartup.keep_trying()` when the server still
  has no watcher after `WATCHER_STARTUP_TIMEOUT` seconds. `_retry_or_stop_server()`, on a
  background thread, logs it at CRITICAL with a traceback, sends `SIGTERM` to the process
  that manages the workers, and re-raises it. An `OSError` from that signal means the
  managing process is gone, so the worker signals itself.
- **Lock acquisition** (`_take_lock()`) — raises `BlockingIOError` when Django's `lock()`
  answers False, and catches `OSError` (which includes it) around opening and locking the
  lock file and writing the holder file, logs at DEBUG, closes the lock file and returns
  False. `attempt()` then checks which server holds the lock.
- **Reading the holder** (`_holder_server_pid()`) — catches `(OSError, ValueError,
  IndexError)`: with no readable record, the holder is treated as another server.
- **Watchdog start itself** — `WatcherStartup.attempt()` and the development server's path
  in `ready()` each catch `(RuntimeError, OSError)` around `watchdog_manager.start()` and
  log at ERROR with a traceback. A production worker tries again; the development server
  continues without a watchdog. Any other exception type propagates.

## Broad catches around the `watchdog` library

Six sites in [`WatchdogManager`](cache_watcher_design.md#44-modelspy),
[`CacheFileMonitorEventHandler`](cache_watcher_design.md#45-modelspy) and
[`WatchdogMonitor`](cache_watcher_design.md#42-watchdogmonpy) catch `Exception`, each
with a comment giving the reason:

- **`WatchdogManager.start(force_recreate)`** — catches around `watchdog.startup()` and
  scheduling the restart timer, logs at ERROR with a traceback, and **re-raises** (bare
  `raise`). This is the one site in the group where the caller still sees the failure.
- **`WatchdogManager.stop()`** — catches around cleaning up the event handler and calling
  `watchdog.stop_observer()`, logs at ERROR without a traceback, and swallows the exception.
  `is_running` stays `True` when the stop failed.
- **`WatchdogManager.restart()`** — wraps the whole stop, flush pending events, clear
  buffer, start sequence, and logs at ERROR with a traceback. After a failure it logs
  a WARNING and schedules the next restart attempt, so the cycle continues. Until that
  attempt runs, `WATCHDOG_RESTART_INTERVAL` later, the watchdog may be stopped and
  filesystem changes go unnoticed.
- **`WatchdogManager._schedule_restart()`** — catches around cancelling the old
  `threading.Timer` and creating and starting the new one, logs at ERROR with a
  traceback, and swallows the exception. A timer that starts but is not alive is
  logged at ERROR without raising.
- **[`CacheFileMonitorEventHandler._buffer_event(event)`](cache_watcher_design.md#_buffer_eventevent)**
  — catches around buffering one filesystem event and starting the processing timer,
  logs the `event.src_path` that failed at ERROR without a traceback, and continues.
  It runs on the `watchdog` observer thread, where an escaping exception would stop
  event delivery.
- **[`WatchdogMonitor.stop_observer()`](cache_watcher_design.md#stop_observer)**
  — catches around unscheduling the watch and `Observer.stop()` / `.join()`, logs at
  ERROR with a traceback, and still clears the observer, event-handler and watch
  references, so a failed stop does not leave a stale reference blocking a future
  restart.

## Database errors during event processing

Both `WatchdogManager._process_pending_events()` (called during `restart()` to avoid
losing buffered events) and
[`CacheFileMonitorEventHandler._process_buffered_events(expected_generation)`](cache_watcher_design.md#_process_buffered_eventsexpected_generation)
(the timer-fired handler) pass the buffered paths to `_apply_directory_changes()`,
which invalidates their
[`DirectoryIndex`](quickbbs_app_design.md#42-directoryindexpy) rows and adds rows
for new directories. Both catch the same tuple, `(RuntimeError, DatabaseError,
OSError, AttributeError)`, log at ERROR without a traceback, and continue. A `finally`
block releases the processing semaphore, so a failed batch neither leaves it held nor
blocks the next processing run, and calls `close_old_connections()`, since both run on
background threads. `_process_buffered_events` also clears its timer reference there.
`DatabaseError` is Django's `django.db.utils.DatabaseError`; `quickbbs` defines no
exception types of its own (see [`quickbbs_exceptions.md`](quickbbs_exceptions.md)).
