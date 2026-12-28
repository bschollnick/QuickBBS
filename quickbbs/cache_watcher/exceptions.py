"""Exceptions raised by cache_watcher."""


class WatcherTimeout(Exception):
    """Raised when a server could not start its filesystem watcher within WATCHER_STARTUP_TIMEOUT."""
