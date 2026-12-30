"""Where the cache_watcher log messages go."""

from __future__ import annotations

from typing import Any

import pytest
from django.conf import settings

pytestmark = pytest.mark.api


def test_watcher_messages_reach_the_main_logs() -> None:
    """The cache_watcher logger does not propagate, so it must name the main log handlers itself."""
    loggers: Any = settings.LOGGING["loggers"]
    logger_settings = loggers["cache_watcher"]
    assert logger_settings["propagate"] is False
    assert {"rotating_file", "error_file"} <= set(logger_settings["handlers"])
