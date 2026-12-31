"""
Function to add missing directories from filesystem to database.

This module walks the albums directory and adds any missing directories to
DirectoryIndex. Added directories are marked cache_invalidated to ensure they
are scanned when accessed via the web.
"""

from __future__ import annotations

import logging
import os
import time

from django.conf import settings
from django.db import DatabaseError, close_old_connections

from quickbbs.common import normalize_fqpn
from quickbbs.management.commands.management_helper import resolve_albums_root
from quickbbs.models import DirectoryIndex

logger = logging.getLogger(__name__)

# Batch size for filesystem-scan existence checks (matches settings.BATCH_SIZES["db_read"])
FS_SCAN_BATCH_SIZE = 500


def _add_missing_subdirectories(parent_path: str, paths: list[str]) -> list[DirectoryIndex]:
    """Add one directory's missing subdirectories together, or one at a time if the database rejects the group."""
    try:
        return DirectoryIndex.add_subdirectories(parent_path, paths)
    except DatabaseError:
        logger.exception("Error adding the subdirectories of %s together; adding them one at a time", parent_path)

    records: list[DirectoryIndex] = []
    for path in paths:
        try:
            _, record = DirectoryIndex.add_directory(path)
        except DatabaseError:
            logger.exception("Error adding directory %s", path)
            continue
        if record is not None:
            records.append(record)
    return records


def _process_missing_directories(
    missing_paths: list[str],
    added_count: int,
    max_count: int,
    start_time: float,
) -> tuple[int, bool]:
    """
    Add missing directories to the database, one parent directory at a time.

    Every added directory is marked invalidated, so that it is rescanned when
    accessed via the web.

    Args:
        missing_paths: List of normalized directory paths to add, parents first
        added_count: Current count of successfully added directories
        max_count: Maximum number of directories to add (0 = unlimited)
        start_time: Start time for rate calculations

    Returns:
        Tuple of (updated added_count, reached_max_count flag)
    """
    paths_by_parent: dict[str, list[str]] = {}
    for path in missing_paths:
        paths_by_parent.setdefault(os.path.dirname(path.rstrip(os.sep)), []).append(path)

    albums_root = DirectoryIndex.get_albums_root()
    for parent_path, paths in paths_by_parent.items():
        if max_count > 0:
            paths = paths[: max_count - added_count]
        try:
            if paths == [albums_root]:
                _, root_record = DirectoryIndex.add_directory(albums_root)
                records = [root_record] if root_record is not None else []
            else:
                records = _add_missing_subdirectories(parent_path, paths)
            DirectoryIndex.objects.filter(pk__in=[record.pk for record in records]).update(cache_invalidated=True, cache_lastscan=time.time())
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("Error adding the subdirectories of %s", parent_path)
            continue

        previous_count = added_count
        added_count += len(records)
        if added_count // 100 > previous_count // 100:
            elapsed_time = time.time() - start_time
            add_rate = added_count / elapsed_time if elapsed_time > 0 else 0
            print(f"Added {added_count} directories ({add_rate:.1f} added/sec)...")
            close_old_connections()

        if 0 < max_count <= added_count:
            print(f"Reached max_count limit of {max_count}")
            return added_count, True

    return added_count, False


def add_directories(max_count: int = 0, start_path: str | None = None) -> None:
    """
    Walk the albums directory and add any missing directories to the database.

    Adds directories to DirectoryIndex, marked cache_invalidated to ensure
    they will be scanned when accessed via the web interface. Directories
    already in the database are not checked: verify_directories() also finds
    removed and changed directories.

    Uses batch existence checks for performance: collects paths in batches and
    queries the database with __in lookups instead of individual exists() calls.
    This reduces database round-trips from N to N/FS_SCAN_BATCH_SIZE.

    Args:
        max_count: Maximum number of directories to add (0 = unlimited)
        start_path: Starting directory path to walk from (default: ALBUMS_PATH/albums)

    Returns:
        None
    """
    print("=" * 60)
    print("Adding missing directories from filesystem to database")
    print("=" * 60)

    albums_root = resolve_albums_root(start_path)
    if albums_root is None:
        return

    print("Walking filesystem and checking database (batch mode)...")

    batch_paths: list[str] = []
    added_count = 0
    scanned_count = 0
    start_time = time.time()
    reached_max = False

    for root, subdirectory_names, _ in os.walk(albums_root):
        if reached_max:
            break
        if settings.IGNORE_DOT_FILES:
            # os.walk() does not enter a directory removed from this list.
            subdirectory_names[:] = [name for name in subdirectory_names if not name.startswith(".")]

        normalized_root = normalize_fqpn(root)
        batch_paths.append(normalized_root)
        scanned_count += 1

        if scanned_count % 1000 == 0:
            elapsed_time = time.time() - start_time
            scan_rate = scanned_count / elapsed_time if elapsed_time > 0 else 0
            print(f"Scanned {scanned_count} directories, added {added_count} ({scan_rate:.1f} dirs/sec)...")

        if len(batch_paths) >= FS_SCAN_BATCH_SIZE:
            existing_paths = set(DirectoryIndex.objects.filter(fqpndirectory__in=batch_paths).values_list("fqpndirectory", flat=True))
            missing_paths = [p for p in batch_paths if p not in existing_paths]

            if missing_paths:
                added_count, reached_max = _process_missing_directories(missing_paths, added_count, max_count, start_time)

            batch_paths = []

    # Process remaining paths in final partial batch
    if batch_paths and not reached_max:
        existing_paths = set(DirectoryIndex.objects.filter(fqpndirectory__in=batch_paths).values_list("fqpndirectory", flat=True))
        missing_paths = [p for p in batch_paths if p not in existing_paths]

        if missing_paths:
            added_count, _ = _process_missing_directories(missing_paths, added_count, max_count, start_time)

    close_old_connections()

    total_time = time.time() - start_time
    scan_rate = scanned_count / total_time if total_time > 0 else 0
    add_rate = added_count / total_time if total_time > 0 else 0

    print("=" * 60)
    print(f"Scanned {scanned_count} filesystem directories")
    print(f"Successfully added {added_count} directories to database")
    print(f"Total time: {total_time:.1f} seconds")
    print(f"Scan rate: {scan_rate:.1f} directories/sec")
    print(f"Add rate: {add_rate:.1f} directories/sec")
    print("=" * 60)
