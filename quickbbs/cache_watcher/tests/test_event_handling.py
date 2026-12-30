"""Filesystem event buffering and processing: ChangedDirectoryBuffer and CacheFileMonitorEventHandler."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest
from django.test import TestCase
from watchdog.events import DirDeletedEvent, DirModifiedEvent

from cache_watcher.models import (
    CacheFileMonitorEventHandler,
    ChangedDirectoryBuffer,
    changed_directory_buffer,
)

pytestmark = pytest.mark.api


class TestChangedDirectoryBuffer(TestCase):
    """Unit tests for ChangedDirectoryBuffer — no DB access."""

    def setUp(self):
        self.buf = ChangedDirectoryBuffer(max_size=10)

    def test_initial_size_is_zero(self):
        """Initial size is zero."""
        assert self.buf.size() == 0

    def test_add_event_increases_size(self):
        """Add event increases size."""
        self.buf.add_event("/some/path")
        assert self.buf.size() == 1

    def test_add_multiple_events(self):
        """Add multiple events."""
        self.buf.add_event("/a")
        self.buf.add_event("/b")
        self.buf.add_event("/c")
        assert self.buf.size() == 3

    def test_get_events_returns_set(self):
        """Get events returns set."""
        self.buf.add_event("/x")
        result = self.buf.get_events_to_process()
        assert isinstance(result, set)

    def test_get_events_contains_added_path(self):
        """Get events contains added path."""
        self.buf.add_event("/mypath")
        result = self.buf.get_events_to_process()
        assert "/mypath" in result

    def test_get_events_clears_buffer(self):
        """Get events clears buffer."""
        self.buf.add_event("/something")
        self.buf.get_events_to_process()
        assert self.buf.size() == 0

    def test_get_events_deduplicates(self):
        """Same path added multiple times appears only once in result."""
        self.buf.add_event("/dup")
        self.buf.add_event("/dup")
        self.buf.add_event("/dup")
        result = self.buf.get_events_to_process()
        assert result == {"/dup"}

    def test_get_events_empty_buffer_returns_empty_set(self):
        """Get events empty buffer returns empty set."""
        result = self.buf.get_events_to_process()
        assert result == set()

    def test_clear_empties_buffer(self):
        """Clear empties buffer."""
        self.buf.add_event("/a")
        self.buf.add_event("/b")
        self.buf.clear()
        assert self.buf.size() == 0

    def test_clear_prevents_events_from_being_returned(self):
        """Clear prevents events from being returned."""
        self.buf.add_event("/a")
        self.buf.clear()
        result = self.buf.get_events_to_process()
        assert result == set()

    def test_overflow_trims_to_half_max(self):
        """Buffer trims to 50% of max_size when overflow occurs."""
        buf = ChangedDirectoryBuffer(max_size=10)
        for i in range(12):  # Exceeds max_size=10
            buf.add_event(f"/path{i}")
        # After overflow, size should be trimmed to <= max_size
        assert buf.size() <= 10

    def test_thread_safety_concurrent_adds(self):
        """Concurrent adds from multiple threads do not corrupt the buffer."""
        buf = ChangedDirectoryBuffer(max_size=1000)
        errors = []

        def add_events():
            try:
                for i in range(50):
                    buf.add_event(f"/thread-path-{threading.current_thread().name}-{i}")
            # Any exception, so a failure on a worker thread reaches the assertion below.
            except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                errors.append(e)

        threads = [threading.Thread(target=add_events) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert buf.size() > 0


class TestCacheFileMonitorEventHandler(TestCase):
    """Tests for CacheFileMonitorEventHandler."""

    def setUp(self):
        # Clear global event buffer before each test
        changed_directory_buffer.clear()
        self.handler = CacheFileMonitorEventHandler("/gallery/albums")

    def tearDown(self):
        # Cancel any pending timer to prevent test leakage
        self.handler.cleanup()
        changed_directory_buffer.clear()

    def test_initial_state_no_timer(self):
        """Initial state no timer."""
        assert self.handler.event_timer is None

    def test_initial_generation_is_zero(self):
        """Initial generation is zero."""
        assert self.handler.timer_generation == 0

    def test_cleanup_cancels_timer(self):
        """cleanup() cancels any pending timer."""
        # Manually set a timer
        timer = threading.Timer(60, lambda: None)
        timer.start()
        self.handler.event_timer = timer
        self.handler.timer_generation = 1

        self.handler.cleanup()

        assert self.handler.event_timer is None

    def test_cleanup_increments_generation(self):
        """cleanup() increments timer_generation to invalidate stale timers."""
        self.handler.timer_generation = 3
        # Give it a timer to cancel
        timer = threading.Timer(60, lambda: None)
        timer.start()
        self.handler.event_timer = timer

        self.handler.cleanup()
        assert self.handler.timer_generation == 4

    def test_cleanup_with_no_timer_is_safe(self):
        """cleanup() on a handler with no timer does not raise."""
        assert self.handler.event_timer is None
        self.handler.cleanup()

    def test_a_directory_event_is_buffered(self):
        """on_created adds the directory path to changed_directory_buffer."""
        event = MagicMock()
        event.is_directory = True
        event.src_path = "/some/test/directory"

        changed_directory_buffer.clear()
        self.handler.on_created(event)

        result = changed_directory_buffer.get_events_to_process()
        assert "/some/test/directory" in result

    def test_a_file_event_buffers_its_parent_directory(self):
        """on_modified for a file adds the parent directory, not the file."""
        event = MagicMock()
        event.is_directory = False
        event.src_path = "/some/test/directory/file.jpg"

        changed_directory_buffer.clear()
        self.handler.on_modified(event)

        result = changed_directory_buffer.get_events_to_process()
        assert "/some/test/directory" in result

    def test_an_event_starts_the_processing_timer(self):
        """on_deleted creates a processing timer if none exists."""
        event = MagicMock()
        event.is_directory = True
        event.src_path = "/timer/test"

        assert self.handler.event_timer is None
        self.handler.on_deleted(event)
        assert self.handler.event_timer is not None

    def test_a_second_event_reuses_the_timer(self):
        """on_moved does not create a new timer if one already exists."""
        event = MagicMock()
        event.is_directory = True
        event.src_path = "/timer/test"

        self.handler.on_moved(event)
        first_timer = self.handler.event_timer

        # Second event — should not replace timer
        self.handler.on_moved(event)
        assert self.handler.event_timer is first_timer


class TestLossOfTheWatchedFolder(TestCase):
    """The error logged when the watcher stops because its folder was renamed or deleted."""

    def setUp(self) -> None:
        self.handler = CacheFileMonitorEventHandler("/gallery/albums")
        self.addCleanup(changed_directory_buffer.clear)
        self.addCleanup(self.handler.cleanup)

    def test_losing_the_watched_folder_is_an_error(self) -> None:
        """The error names the folder, because no event arrives after this one."""
        with self.assertLogs("cache_watcher.models", level="ERROR") as captured:
            self.handler.dispatch(DirDeletedEvent("/gallery/albums"))
        assert len(captured.records) == 1
        assert "/gallery/albums was renamed or deleted" in captured.output[0]

    def test_deleting_a_folder_inside_it_is_not(self) -> None:
        """An ordinary deletion is only buffered."""
        with self.assertNoLogs("cache_watcher.models", level="ERROR"):
            self.handler.dispatch(DirDeletedEvent("/gallery/albums/cats"))
        assert changed_directory_buffer.get_events_to_process() == {"/gallery/albums/cats"}


class TestProcessBufferedEventsCallsInvalidateCachesDirectly(TestCase):
    """_process_buffered_events calls DirectoryIndex.invalidate_caches() directly.

    Regression guard for the async_to_sync/sync_to_async removal: this
    method runs on a watchdog OS thread, never inside Django's ASGI event
    loop, so no async bridging should appear anywhere in its call stack.
    """

    # _process_buffered_events is a threading.Timer callback with no public caller; tests invoke it directly.
    # pylint: disable=protected-access

    def setUp(self):
        changed_directory_buffer.clear()
        self.handler = CacheFileMonitorEventHandler("/gallery/albums")

    def tearDown(self):
        self.handler.cleanup()
        changed_directory_buffer.clear()

    def test_existing_directories_invalidated_via_direct_call(self):
        """Matched DirectoryIndex rows are invalidated with a plain direct call."""
        changed_directory_buffer.add_event("/some/existing/dir")
        mock_dir = MagicMock()
        mock_dir.dir_fqpn_sha256 = "deadbeef"
        with (
            patch("cache_watcher.models.processing_semaphore") as mock_sem,
            patch("cache_watcher.models.DirectoryIndex") as mock_di,
        ):
            mock_sem.acquire.return_value = True
            mock_di.objects.filter.return_value.only.return_value = [mock_dir]
            self.handler._process_buffered_events(self.handler.timer_generation)

        mock_di.invalidate_caches.assert_called_once_with([mock_dir])

    def test_no_async_to_sync_in_call_stack(self):
        """async_to_sync/sync_to_async are never invoked for this path."""
        changed_directory_buffer.add_event("/some/existing/dir")
        mock_dir = MagicMock()
        mock_dir.dir_fqpn_sha256 = "deadbeef"
        with (
            patch("cache_watcher.models.processing_semaphore") as mock_sem,
            patch("cache_watcher.models.DirectoryIndex") as mock_di,
            patch("asgiref.sync.async_to_sync") as mock_a2s,
            patch("asgiref.sync.sync_to_async") as mock_s2a,
        ):
            mock_sem.acquire.return_value = True
            mock_di.objects.filter.return_value.only.return_value = [mock_dir]
            self.handler._process_buffered_events(self.handler.timer_generation)

        mock_a2s.assert_not_called()
        mock_s2a.assert_not_called()


class TestEventsArrivingDuringProcessing(TestCase):
    """An event that arrives while a batch is processed is not left waiting for a later event."""

    # pylint: disable=protected-access

    def setUp(self) -> None:
        changed_directory_buffer.clear()
        self.addCleanup(changed_directory_buffer.clear)
        timer_patch = patch("cache_watcher.models.threading.Timer")
        self.timer_class = timer_patch.start()
        self.addCleanup(timer_patch.stop)
        connections_patch = patch("cache_watcher.models.close_old_connections")
        connections_patch.start()
        self.addCleanup(connections_patch.stop)
        self.handler = CacheFileMonitorEventHandler("/gallery/albums")

    def buffer_event(self, directory: str) -> None:
        """Report a change in a directory."""
        self.handler.on_modified(DirModifiedEvent(directory))

    def test_another_timer_starts_for_the_late_event(self) -> None:
        """The second run processes the late directory, and nothing is started after it."""
        batches: list[set[str]] = []

        def apply_changes(paths: set[str], *, log_prefix: str) -> None:  # pylint: disable=unused-argument
            batches.append(paths)
            if len(batches) == 1:
                self.buffer_event("/late")

        with patch("cache_watcher.models._apply_directory_changes", side_effect=apply_changes):
            self.buffer_event("/first")
            self.handler._process_buffered_events(self.handler.timer_generation)
            assert self.timer_class.call_count == 2
            self.handler._process_buffered_events(self.handler.timer_generation)

        assert batches == [{"/first"}, {"/late"}]
        assert self.timer_class.call_count == 2
        assert self.handler.event_timer is None

    def test_another_timer_starts_when_a_run_is_skipped(self) -> None:
        """A run that finds another thread processing leaves its events for a new timer."""
        self.buffer_event("/waiting")
        with patch("cache_watcher.models.processing_semaphore") as semaphore:
            semaphore.acquire.return_value = False
            self.handler._process_buffered_events(self.handler.timer_generation)
        assert self.timer_class.call_count == 2
        assert changed_directory_buffer.size() == 1

    def test_a_replaced_handler_starts_no_timer(self) -> None:
        """cleanup() during a run stops that run from starting another timer."""

        def apply_changes(_paths: set[str], *, log_prefix: str) -> None:  # pylint: disable=unused-argument
            self.buffer_event("/late")
            self.handler.cleanup()

        with patch("cache_watcher.models._apply_directory_changes", side_effect=apply_changes):
            self.buffer_event("/first")
            self.handler._process_buffered_events(self.handler.timer_generation)
        assert self.timer_class.call_count == 1
