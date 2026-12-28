"""Filtered directory listings read from disk for the gallery's database sync."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import NamedTuple

from django.conf import settings

import filetypes.models as filetype_models
from quickbbs.common import normalize_string_lower, normalize_string_title


class DiskListing(NamedTuple):
    """One directory's filtered contents, each keyed by title-cased name.

    The entries are `Path` objects, which cache nothing: every `is_dir()` or
    `stat()` on one is a filesystem call.
    """

    directories: dict[str, Path]
    files: dict[str, Path]


def _filter_and_process_item(
    item: os.DirEntry[str], ext_ignore: Collection[str], files_ignore: Collection[str], ignore_dots: bool
) -> tuple[str, Path, bool] | None:
    """
    Filter and process a single directory item.

    ASYNC-SAFE: Pure function with no DB/IO operations (file stats only)

    Args:
        item: os.DirEntry object to process
        ext_ignore: Set of file extensions to ignore
        files_ignore: Set of filenames to ignore
        ignore_dots: Whether to ignore dot files

    Returns:
        Tuple of (title_cased_name, path, is_directory) if item passes filters, None otherwise
    """
    try:
        name_lower = normalize_string_lower(item.name)

        # Skip dot files early if configured
        if ignore_dots and name_lower.startswith("."):
            return None

        # Skip ignored files early
        if name_lower in files_ignore:
            return None

        # Determine file extension
        is_directory = item.is_dir()
        if is_directory:
            fext = ".dir"
        else:
            # Use pathlib for consistent extension extraction (matches utilities.py pattern)
            path_obj = Path(name_lower)
            fext = path_obj.suffix or ".none"

        # Skip ignored extensions and unknown filetypes
        if fext in ext_ignore or not filetype_models.filetypes.filetype_exists_by_ext(fext):
            return None

        return (normalize_string_title(item.name), Path(item.path), is_directory)

    except (OSError, PermissionError):
        # Skip items we can't access
        return None


def _process_items(items: Iterable[os.DirEntry[str]], ext_ignore: Collection[str], files_ignore: Collection[str], ignore_dots: bool) -> DiskListing:
    """
    Process directory items with filtering.

    Core processing logic shared by both single-threaded and batched processing.
    Iterates through items, applies filters, and separates directories from files.

    ASYNC-SAFE: Pure function with no DB/IO operations (file stats only)

    Args:
        items: Iterable of os.DirEntry objects to process
        ext_ignore: Set of file extensions to ignore
        files_ignore: Set of filenames to ignore
        ignore_dots: Whether to ignore dot files

    Returns:
        The entries that passed the filters
    """
    listing = DiskListing(directories={}, files={})
    for item in items:
        processed_item = _filter_and_process_item(item, ext_ignore, files_ignore, ignore_dots)
        if processed_item:
            name, path, is_directory = processed_item
            if is_directory:
                listing.directories[name] = path
            else:
                listing.files[name] = path
    return listing


def return_disk_listing_sync(fqpn: str) -> tuple[bool, DiskListing]:
    """
    Synchronous version of return_disk_listing for use in sync contexts.

    Scans a directory and returns filtered file/directory entries.
    Obeys EXTENSIONS_TO_IGNORE, FILES_TO_IGNORE, and IGNORE_DOT_FILES settings.

    Args:
        fqpn: The fully qualified pathname of the directory to scan

    Returns:
        Tuple of (success_status, listing). The listing is empty when the
        directory cannot be read.
    """
    try:
        with os.scandir(fqpn) as scanner:
            items = list(scanner)
        return _single_threaded_listing(items)
    except (FileNotFoundError, NotADirectoryError, OSError):
        return False, DiskListing(directories={}, files={})


async def return_disk_listing(fqpn, **kwargs) -> tuple[bool, DiskListing]:
    """
    Async version of return_disk_listing. Delegates to sync version via thread.

    This code obeys the following quickbbs_settings, settings:
    * EXTENSIONS_TO_IGNORE
    * FILES_TO_IGNORE
    * IGNORE_DOT_FILES

    Args:
        fqpn: The fully qualified pathname of the directory to scan
        **kwargs: Accepted for backward compatibility (use_async, batch_size, max_workers)

    Returns:
        Tuple of (success_status, listing)
    """
    return await asyncio.to_thread(return_disk_listing_sync, fqpn)


def _single_threaded_listing(items: Iterable[os.DirEntry[str]]) -> tuple[bool, DiskListing]:
    """
    Single-threaded processing - most efficient for small directories.

    ASYNC-SAFE: Uses _process_items which is async-safe

    Args:
        items: Iterable of os.DirEntry objects to process

    Returns:
        Tuple of (success_status, listing)
    """
    # Pre-compute settings checks
    ext_ignore = settings.EXTENSIONS_TO_IGNORE
    files_ignore = settings.FILES_TO_IGNORE
    ignore_dots = settings.IGNORE_DOT_FILES

    # Use shared processing logic
    return True, _process_items(items, ext_ignore, files_ignore, ignore_dots)


# Alias for backward compatibility
return_disk_listing_async = return_disk_listing
