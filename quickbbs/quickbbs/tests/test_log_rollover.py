"""Rollover of a log file that several processes share."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from quickbbs.settings import SafeTimedRotatingFileHandler

pytestmark = pytest.mark.api


def _handler_due_for_rollover(log_path: Path) -> SafeTimedRotatingFileHandler:
    """Return a midnight handler whose rollover time has just passed."""
    handler = SafeTimedRotatingFileHandler(log_path, when="midnight", encoding="utf-8")
    handler.rolloverAt = int(time.time()) - 10
    return handler


def _log(handler: logging.Handler, message: str) -> None:
    """Emit one message through `handler`."""
    handler.emit(logging.makeLogRecord({"msg": message}))


def test_missing_log_file_rolls_over_once(tmp_path: Path) -> None:
    """A missing log file is recreated, and no empty dated file is left behind."""
    log_path = tmp_path / "app.log"
    handler = _handler_due_for_rollover(log_path)
    log_path.unlink()
    _log(handler, "first")
    _log(handler, "second")
    handler.close()
    assert [path.name for path in tmp_path.iterdir()] == ["app.log"]
    assert log_path.read_text(encoding="utf-8") == "first\nsecond\n"


def test_second_process_logs_to_the_new_file(tmp_path: Path) -> None:
    """A handler that rolls over after another one did writes to the new log file."""
    log_path = tmp_path / "app.log"
    first = _handler_due_for_rollover(log_path)
    second = _handler_due_for_rollover(log_path)
    _log(first, "from first")
    _log(second, "from second")
    first.close()
    second.close()
    assert log_path.read_text(encoding="utf-8") == "from first\nfrom second\n"
