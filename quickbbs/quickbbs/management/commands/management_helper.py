"""
Helper functions for Django management commands.

Provides common utilities used across multiple management commands for
directory validation, cache invalidation, and database maintenance.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from django.db import transaction
from django.db.models import Exists, OuterRef

from quickbbs.cache_registry import clear_layout_cache_for_directories
from quickbbs.common import normalize_fqpn
from quickbbs.models import DirectoryIndex, FileIndex

# Links saved per UPDATE in repair_links()
LINK_UPDATE_BATCH_SIZE = 250


def resolve_albums_root(start_path: str | None) -> str | None:
    """
    Resolve, validate, and confirm on-disk existence of a scan operation's root.

    If start_path is supplied, it becomes the operation's scope and must lie
    within the real albums root — used by add_directories()/add_files() so
    each is independently safe against an out-of-tree --start rather than
    relying solely on scan.py's Command.handle() having validated it first.

    Args:
        start_path: Optional starting directory path (raw, unnormalized);
            defaults to ALBUMS_PATH/albums when None.

    Returns:
        The normalized, existing albums root to scan from, or None if
        start_path lies outside the real albums root, or the resolved root
        does not exist on disk (caller should abort; an error message is
        already printed in either case).
    """
    if start_path:
        albums_root = normalize_fqpn(start_path)
        if not DirectoryIndex.is_in_albums_tree(albums_root):
            print(f"ERROR: --start path is outside the albums root: {albums_root}")
            return None
    else:
        albums_root = DirectoryIndex.get_albums_root()

    if not os.path.exists(albums_root):
        print(f"ERROR: Albums root does not exist: {albums_root}")
        return None

    print(f"Scanning albums root: {albums_root}")
    return albums_root


def invalidate_empty_directories(start_path: str | None = None, verbose: bool = True) -> int:
    """
    Mark directories with 0 files as cache-invalidated.

    Args:
        start_path: Optional starting directory path to filter directories
        verbose: Whether to print progress messages (default: True)

    Returns:
        Number of directories invalidated
    """
    empty_directories_query = DirectoryIndex.objects.filter(~Exists(FileIndex.objects.filter(home_directory=OuterRef("pk"))))

    # Filter to start_path if specified
    if start_path:
        normalized_start = normalize_fqpn(start_path)
        if not DirectoryIndex.is_in_albums_tree(normalized_start):
            if verbose:
                print(f"WARNING: --start path is outside the albums root, skipping: {normalized_start}")
            return 0
        empty_directories_query = empty_directories_query.filter(fqpndirectory__startswith=normalized_start)

    empty_pks = list(empty_directories_query.values_list("pk", flat=True))
    empty_count = len(empty_pks)

    if empty_count == 0:
        if verbose:
            print("No empty directories found to invalidate")
        return 0

    if verbose:
        print(f"Found {empty_count} empty directories to invalidate")

    now = time.time()
    invalidated_count = DirectoryIndex.objects.filter(pk__in=empty_pks).update(cache_invalidated=True, cache_lastscan=now)

    if verbose:
        print(f"Invalidated {invalidated_count} empty directories in cache")

    return invalidated_count


def invalidate_directories_with_null_sha256(start_path: str | None = None, verbose: bool = True) -> int:
    """
    Find files with NULL SHA256 and invalidate their parent directories.

    This ensures that directories containing files without SHA256 hashes
    will be rescanned and have their files' hashes calculated.

    Args:
        start_path: Optional starting directory path to filter files
        verbose: Whether to print progress messages (default: True)

    Returns:
        Number of directories invalidated
    """
    if verbose:
        print("-" * 60)
        print("Checking for files with NULL SHA256...")

    # Normalize start_path if provided
    normalized_start = normalize_fqpn(start_path) if start_path else None
    if normalized_start is not None and not DirectoryIndex.is_in_albums_tree(normalized_start):
        if verbose:
            print(f"WARNING: --start path is outside the albums root, skipping: {normalized_start}")
            print("-" * 60)
        return 0

    # Query for files with NULL SHA256 using FileIndex classmethod
    files_without_sha = FileIndex.find_files_without_sha(start_path=normalized_start)

    # Count before getting directories
    file_count = files_without_sha.count()
    if verbose:
        print(f"Found {file_count} files with NULL SHA256")

    if file_count == 0:
        if verbose:
            print("No directories need invalidation.")
            print("-" * 60)
        return 0

    # Get distinct list of directories containing files without SHA256
    # Use values_list to get just the directory IDs efficiently
    directory_ids = files_without_sha.values_list("home_directory_id", flat=True).distinct()

    directories_to_invalidate = list(DirectoryIndex.objects.filter(id__in=directory_ids))
    invalidated_count = len(directories_to_invalidate)
    if verbose:
        print(f"Found {invalidated_count} directories containing files without SHA256")

    if directories_to_invalidate:
        DirectoryIndex.invalidate_caches(directories_to_invalidate)

    if verbose:
        print(f"Invalidated {invalidated_count} directories")
        print("-" * 60)

    return invalidated_count


@dataclass
class LinkRepairResult:
    """What repair_links() found. Link files are given as paths."""

    checked: int = 0
    # (link, previous target or None, new target)
    repointed: list[tuple[str, str | None, str]] = field(default_factory=list)
    # The link itself no longer resolves, but its recorded gallery directory exists.
    kept: list[str] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)


def repair_links(start_path: str | None = None, dry_run: bool = False) -> LinkRepairResult:
    """
    Resolve every recorded link file again and correct its target.

    A link counts as broken when it cannot be resolved to a gallery directory
    that exists on disk and its recorded target does not exist either. The
    record of a broken link is left as it is.

    Args:
        start_path: Normalized directory path; only links under it are checked.
        dry_run: When True, report corrections without saving them.

    Returns:
        The links that were corrected, kept, broken, or missing on disk.
    """
    result = LinkRepairResult()
    to_update: list[FileIndex] = []
    links = list(
        FileIndex.objects.filter(filetype__is_link=True, delete_pending=False)
        .select_related("filetype", "virtual_directory", "home_directory")
        .order_by("home_directory__fqpndirectory", "name")
    )
    for link in links:
        home = link.home_directory
        # The path is compared here because filtering on type and path in one
        # query makes PostgreSQL read every file under start_path.
        if start_path and (home is None or not home.fqpndirectory.startswith(start_path)):
            continue
        result.checked += 1
        link_path = os.path.join(home.fqpndirectory, link.name) if home else f"{link.name}  (no home_directory)"
        if home is None or not os.path.exists(link_path):
            result.missing_files.append(link_path)
            continue

        current = link.virtual_directory
        target = FileIndex.process_link_file(Path(link_path), link.filetype, link.name)
        if target is None or not os.path.isdir(target.fqpndirectory):
            current_exists = not link.virtual_directory_needs_repair() and current is not None and os.path.isdir(current.fqpndirectory)
            (result.kept if current_exists else result.broken).append(link_path)
        elif current is None or target.pk != current.pk:
            result.repointed.append((link_path, current.fqpndirectory if current else None, target.fqpndirectory))
            link.virtual_directory = target
            to_update.append(link)

    if to_update and not dry_run:
        with transaction.atomic():
            FileIndex.objects.bulk_update(to_update, ["virtual_directory"], batch_size=LINK_UPDATE_BATCH_SIZE)
        clear_layout_cache_for_directories({link.home_directory_id for link in to_update})
    return result
