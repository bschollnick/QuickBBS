"""CacheWatcherConfig.ready(): which processes start the watchdog, and how."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.apps import apps

pytestmark = pytest.mark.api


@pytest.mark.parametrize(
    ("role", "started_directly", "elected"),
    [("not_a_server", 0, 0), ("dev_server", 1, 0), ("production_server", 0, 1)],
)
def test_ready_starts_the_watchdog_by_role(role: str, started_directly: int, elected: int) -> None:
    """Only a production worker goes through WatcherStartup."""
    config = apps.get_app_config("CacheWatcher")
    with (
        patch("cache_watcher.apps.server_role", return_value=role),
        patch("cache_watcher.apps.WatcherStartup") as startup_class,
        patch("cache_watcher.models.watchdog_manager") as manager,
        patch.object(config, "_watcher_startup", None),
    ):
        config.ready()
    assert manager.start.call_count == started_directly
    assert startup_class.return_value.run.call_count == elected
