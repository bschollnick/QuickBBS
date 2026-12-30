"""Starting the watcher: the lock shared between servers, retries, and stopping a server that never gets one."""

from __future__ import annotations

import signal
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from django.conf import settings

from cache_watcher.exceptions import WatcherTimeout
from cache_watcher.startup import WatcherStartup, server_pid

pytestmark = pytest.mark.api

# pylint: disable=protected-access,redefined-outer-name


@pytest.fixture
def lock_path(tmp_path: Path) -> str:
    """Return the path of a lock file no server uses."""
    return str(tmp_path / "watchdog.lock")


@pytest.fixture
def clock() -> Iterator[Mock]:
    """Replace the clock: sleep() advances it at once. The mock records the sleeps."""
    now = 0.0

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    with patch("cache_watcher.startup.time") as fake_time:
        fake_time.monotonic.side_effect = lambda: now
        fake_time.sleep.side_effect = sleep
        yield fake_time


def other_server(lock_path: str) -> WatcherStartup:
    """Return the startup of another server, which holds the lock."""
    other = WatcherStartup(Mock(), lock_path)
    with patch("cache_watcher.startup.server_pid", return_value=server_pid() + 1):
        assert other.attempt()
    return other


def release(startup: WatcherStartup) -> None:
    """Release the lock, as the operating system does when a process exits."""
    assert startup._lock_file is not None
    startup._lock_file.close()


def test_the_first_worker_starts_the_watcher(lock_path: str) -> None:
    """A free lock is taken and the watcher started."""
    start_watcher = Mock()
    assert WatcherStartup(start_watcher, lock_path).attempt()
    start_watcher.assert_called_once_with()


def test_a_second_worker_of_the_same_server_is_satisfied(lock_path: str) -> None:
    """The other workers neither start a watcher nor retry, so they never time out."""
    first = WatcherStartup(Mock(), lock_path)
    assert first.attempt()
    start_watcher = Mock()
    with patch("cache_watcher.startup.threading.Thread") as thread_class:
        WatcherStartup(start_watcher, lock_path).run()
    thread_class.assert_not_called()
    start_watcher.assert_not_called()


def test_a_refused_attempt_keeps_the_holders_record(lock_path: str) -> None:
    """Every later worker can still read which server holds the lock."""
    holder = other_server(lock_path)
    holder_file = Path(f"{lock_path}.holder")
    record = holder_file.read_text(encoding="utf-8")
    assert not WatcherStartup(Mock(), lock_path).attempt()
    assert holder_file.read_text(encoding="utf-8") == record != ""
    release(holder)


def test_the_lock_file_is_never_read(lock_path: str) -> None:
    """Windows lets no other process read it, and a worker must still see that its own server has the watcher."""
    first = WatcherStartup(Mock(), lock_path)
    assert first.attempt()
    assert Path(lock_path).read_text(encoding="utf-8") == ""
    Path(lock_path).chmod(0o200)
    start_watcher = Mock()
    assert WatcherStartup(start_watcher, lock_path).attempt()
    start_watcher.assert_not_called()
    release(first)


def test_the_watcher_starts_once_the_other_server_exits(lock_path: str, clock: Mock) -> None:
    """The lock is free on the second retry."""
    holder = other_server(lock_path)
    start_watcher = Mock()
    startup = WatcherStartup(start_watcher, lock_path)
    assert not startup.attempt()
    advance = clock.sleep.side_effect

    def sleep(seconds: float) -> None:
        advance(seconds)
        if clock.sleep.call_count == 2:
            release(holder)

    clock.sleep.side_effect = sleep
    startup.keep_trying()
    assert clock.sleep.call_count == 2
    start_watcher.assert_called_once_with()


def test_retries_every_five_minutes_for_thirty_minutes(lock_path: str, clock: Mock) -> None:
    """Six retries, then WatcherTimeout."""
    holder = other_server(lock_path)
    with pytest.raises(WatcherTimeout, match="30 minutes"):
        WatcherStartup(Mock(), lock_path).keep_trying()
    assert [call.args[0] for call in clock.sleep.call_args_list] == [300] * 6
    assert (settings.WATCHER_RETRY_INTERVAL, settings.WATCHER_STARTUP_TIMEOUT) == (300, 1800)
    release(holder)


@pytest.mark.usefixtures("clock")
def test_a_watcher_that_cannot_start_is_retried(lock_path: str) -> None:
    """The worker keeps the lock and tries the watcher again."""
    start_watcher = Mock(side_effect=[OSError("no such volume"), None])
    startup = WatcherStartup(start_watcher, lock_path)
    assert not startup.attempt()
    startup.keep_trying()
    assert start_watcher.call_count == 2


@pytest.mark.usefixtures("clock")
def test_a_timeout_stops_the_server(lock_path: str) -> None:
    """The process that manages the workers is told to stop, and the exception is not hidden."""
    holder = other_server(lock_path)
    with (
        patch("cache_watcher.startup.server_pid", return_value=4242),
        patch("cache_watcher.startup.os.kill") as kill,
        pytest.raises(WatcherTimeout),
    ):
        WatcherStartup(Mock(), lock_path)._retry_or_stop_server()
    kill.assert_called_once_with(4242, signal.SIGTERM)
    release(holder)
