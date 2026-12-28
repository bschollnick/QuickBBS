"""
Project-wide pytest configuration for QuickBBS.

This conftest.py is discovered automatically by pytest because it sits at
the root of testpaths (quickbbs/) defined in pytest.ini.  Fixtures defined
here are available to every test file in the project without importing.
"""

import logging
import signal
import warnings
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection


def _detach_log_files() -> None:
    """Replace every file handler set up by settings.LOGGING, so that tests do not write to the live logs."""
    logger_names: Any = settings.LOGGING["loggers"]
    for configured_logger in [logging.getLogger(), *map(logging.getLogger, logger_names)]:
        for log_handler in list(configured_logger.handlers):
            if isinstance(log_handler, logging.FileHandler):
                configured_logger.removeHandler(log_handler)
                # A logger with no handler at all prints its warnings to stderr.
                configured_logger.addHandler(logging.NullHandler())
                log_handler.close()


def pytest_configure() -> None:
    """Restore SIGINT handling, detach the log files, and guard against non-test database names.

    Abort immediately if the configured database name does not look like a
    test database.  This is a hard safety guard — if the Django test runner
    has not redirected connections to a test-prefixed database, we refuse to
    run rather than risk truncating production data.

    TransactionTestCase (and Django's test runner generally) issues TRUNCATE
    against every table it touches.  Running that against a production database
    is catastrophic and irreversible.
    """
    # cache_watcher/__init__.py registers watchdog.shutdown as the SIGINT handler,
    # which calls sys.exit(0). Restore the default handler so pytest's own Ctrl+C
    # handling works correctly and doesn't abort mid-test-setup.
    signal.signal(signal.SIGINT, signal.default_int_handler)

    # pytest-django has already run django.setup(), which opens the log files.
    _detach_log_files()

    database: Any = settings.DATABASES.get("default", {})
    db_name = database.get("NAME", "")
    test_name = database.get("TEST", {}).get("NAME", f"test_{db_name}")

    # The database name at runtime during pytest must start with "test_".
    # We can't check the *active* connection name here (Django hasn't set it
    # up yet), but we can verify the TEST key is configured safely.
    if db_name and not db_name.startswith("test_") and not test_name.startswith("test_"):
        pytest.exit(
            f"SAFETY ABORT: Configured test database name '{test_name}' does not "
            f"start with 'test_'. Refusing to run tests to protect production data. "
            f"Set DATABASES['default']['TEST']['NAME'] to a name starting with 'test_'.",
            returncode=3,
        )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Abort the run if any collected test would TRUNCATE database tables.

    TransactionTestCase resets state by issuing TRUNCATE against every table
    it touches instead of rolling back a transaction.  It has wiped the
    production database twice in this project's history.  Only TestCase
    (which subclasses TransactionTestCase but rolls back) is permitted.
    The same truncation behavior applies to pytest-django's
    ``@pytest.mark.django_db(transaction=True)`` marker.

    Args:
        items: The list of collected test items.
    """
    from django.test import TestCase, TransactionTestCase

    offenders: set[str] = set()
    for item in items:
        cls = getattr(item, "cls", None)
        if cls is not None and issubclass(cls, TransactionTestCase) and not issubclass(cls, TestCase):
            offenders.add(f"{cls.__module__}.{cls.__name__}")
        marker = item.get_closest_marker("django_db")
        if marker is not None and (marker.kwargs.get("transaction") or (marker.args and marker.args[0] is True)):
            offenders.add(item.nodeid)

    if offenders:
        pytest.exit(
            "SAFETY ABORT: TransactionTestCase (or django_db(transaction=True)) detected: "
            f"{sorted(offenders)}. These TRUNCATE all database tables between tests. "
            "Use django.test.TestCase instead.",
            returncode=3,
        )


@pytest.fixture(scope="session", autouse=True)
def django_db_setup(django_db_setup, django_db_blocker):
    # The parameter name must match the base fixture it overrides.
    # pytest-django requires this so it can inject and extend the base fixture.
    # pylint: disable=redefined-outer-name
    """Ensure the filetypes table is populated once per test session.

    Also force-reloads the in-memory filetype cache. AppConfig.ready() calls
    load_filetypes() at startup against an empty test DB, caching an empty dict.
    After refresh_filetypes populates the table, load_filetypes(force=True) clears
    that stale cache so subsequent callers see the real data.
    """
    from filetypes.models import load_filetypes

    # This session-scoped hook also runs in a session where no test uses the
    # database, and then the connection still points at the LIVE database.
    # Seed nothing unless it points at the test database.
    if connection.settings_dict["NAME"] != settings.DATABASES["default"]["TEST"]["NAME"]:
        return
    with django_db_blocker.unblock():
        call_command("refresh_filetypes")
        load_filetypes(force=True)
        _warn_about_leftover_directories()


def _warn_about_leftover_directories() -> None:
    """Warn when a reused test database already holds DirectoryIndex rows.

    Every test's writes roll back, so rows present at session start were
    committed by something outside a test transaction. Their paths name the
    test that made them; `--create-db` starts clean.
    """
    # Deferred like load_filetypes: models load only after pytest-django sets Django up.
    from quickbbs.models import DirectoryIndex  # pylint: disable=import-outside-toplevel

    leftover = list(DirectoryIndex.objects.values_list("fqpndirectory", flat=True)[:20])
    if leftover:
        warnings.warn(
            f"Reused test database already holds {DirectoryIndex.objects.count()} DirectoryIndex row(s), "
            f"committed outside a test transaction; first paths: {leftover}",
            stacklevel=1,
        )
