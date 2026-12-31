"""
Django management command for file system integrity and maintenance.

Provides commands to verify and maintain the integrity of the QuickBBS gallery
database against the actual file system. Includes functionality for:
- Verifying directories and files exist and are valid
- Adding missing directories and files to the database
- Generating missing thumbnails
- Maintaining database consistency with the file system

Usage:
    python manage.py scan --verify_directories
    python manage.py scan --verify_files
    python manage.py scan --add_directories [--max_count N] [--start PATH]
    python manage.py scan --add_files [--max_count N] [--start PATH]
    python manage.py scan --add_thumbnails [--max_count N]
    python manage.py scan --verify_thumbnails
    python manage.py scan --fix_rotated_thumbnails [--max_count N] [--start PATH]

The --verify operations check everything, so they find changes that nothing
flagged, such as those made while the web server was stopped:
--verify_directories compares every directory with the disk, and --verify_files
rescans the files of every directory in the database.

The --add operations are faster and do less: --add_directories only adds
directories that the database lacks, and --add_files rescans only the
directories already flagged, by the web server's watcher or by an earlier scan.
"""

from __future__ import annotations

import os
import sys
import time
from itertools import batched

from cachetools.keys import hashkey
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, transaction
from django.db.models import Exists, OuterRef
from django.db.models.functions import Length
from PIL import Image

from interactive_fiction.ingestion import ingest_stories, verify_stories
from interactive_fiction.models import Story
from quickbbs.common import normalize_fqpn
from quickbbs.directoryindex import directoryindex_cache, update_database_from_disk
from quickbbs.management.commands.add_directories import add_directories
from quickbbs.management.commands.add_files import add_files
from quickbbs.management.commands.add_thumbnails import add_thumbnails
from quickbbs.management.commands.management_helper import (
    invalidate_directories_with_null_sha256,
    invalidate_empty_directories,
    repair_links,
    resolve_albums_root,
)
from quickbbs.models import DirectoryIndex, FileIndex
from thumbnails.engine import create_thumbnails_from_path, has_rotation
from thumbnails.exceptions import MediaProcessingError
from thumbnails.models import ThumbnailFiles, is_all_white_thumbnail

# Batch size for chunked processing operations
BULK_UPDATE_BATCH_SIZE = 250

# The operations that check link files; the others only handle thumbnails.
_DIRECTORY_AND_FILE_OPERATIONS = ("verify_directories", "verify_files", "add_directories", "add_files")


def _process_directory_verification_chunk(
    directory_pks: list[int],
    deleted_count: int,
    changed_count: int,
) -> tuple[int, int]:
    """
    Remove the directories that are hidden or gone from disk, and flag the ones that have changed.

    A directory that cannot be read for any reason other than being gone,
    such as a permission or drive error, is left as it is.

    Args:
        directory_pks: List of DirectoryIndex primary keys to process
        deleted_count: Current count of deleted directories
        changed_count: Current count of directories flagged for rescanning

    Returns:
        Tuple of (updated deleted_count, updated changed_count)
    """
    # Fetch full directory objects for this chunk
    directories = list(DirectoryIndex.objects.filter(pk__in=directory_pks).order_by("fqpndirectory"))

    missing_dirs = []
    changed_dirs = []

    for directory in directories:
        if DirectoryIndex.is_hidden(directory.fqpndirectory):
            print(f"Directory: {directory.fqpndirectory} is hidden")
            missing_dirs.append(directory)
            continue
        try:
            lastmod = os.stat(directory.fqpndirectory).st_mtime
        except (FileNotFoundError, NotADirectoryError):
            print(f"Directory: {directory.fqpndirectory} does not exist")
            missing_dirs.append(directory)
            continue
        except OSError as e:
            print(f"Directory: {directory.fqpndirectory} could not be read: {e}")
            continue
        if directory.lastmod != lastmod:
            directory.lastmod = lastmod
            changed_dirs.append(directory)

    if changed_dirs:
        DirectoryIndex.save_modification_times(changed_dirs)
        changed_count += len(changed_dirs)

    # Bulk-remove cache entries and delete missing directories in one pass each
    if missing_dirs:
        DirectoryIndex.invalidate_caches(missing_dirs)
        DirectoryIndex.objects.filter(pk__in=[d.pk for d in missing_dirs]).delete()
        deleted_count += len(missing_dirs)

    return deleted_count, changed_count


def verify_directories(start_path: str | None = None, max_count: int = 0):
    """
    Compare every directory in the database with the filesystem.

    Every directory is checked, whether or not it is flagged, so this finds
    changes made while no watcher was running. add_directories() only adds.

    - Removes directories that are hidden or gone from disk
    - Flags directories whose modification time has changed for rescanning
    - Adds and flags directories that the database lacks, at any depth
    - Repairs directories that have no parent

    Nothing is changed when the starting directory is not on disk, as when its
    drive is not mounted. Uses chunked PK processing to avoid loading all directories into memory.
    Includes timing statistics and batch processing for efficiency.

    Args:
        start_path: Starting directory path to verify from (default: ALBUMS_PATH/albums)
        max_count: Maximum number of directories to process (0 = unlimited)

    Returns:
        None
    """
    print("=" * 60)
    print("Checking for invalid directories in Database (eg. Deleted, Moved, etc).")
    print("=" * 60)
    if resolve_albums_root(start_path) is None:
        return
    start_time = time.time()
    albums_root = DirectoryIndex.get_albums_root()

    # NOTE: The pre-verification invalidate_empty_directories call below appears
    # redundant — at this point no deletions have occurred yet, so any empty
    # directories here will still be empty at the post-verification call (line ~216).
    # Commented out pending verification that removing it causes no unexpected side
    # effects. The post-verification call at the end of this function is sufficient.
    # print("-" * 30)
    # print("Invalidating empty directories (before verification)...")
    # invalidate_empty_directories(start_path=start_path, verbose=True)
    # print("-" * 30)

    # Build base queryset
    if start_path:
        normalized_start = normalize_fqpn(start_path)
        print(f"Filtering directories under: {normalized_start}")
        base_qs = DirectoryIndex.objects.filter(fqpndirectory__startswith=normalized_start).order_by("fqpndirectory")
    else:
        print("Gathering all directories")
        base_qs = DirectoryIndex.objects.order_by("fqpndirectory")

    # Fetch only primary keys (lightweight) — len() gives the starting count for free,
    # avoiding a separate COUNT(*) query.
    all_pks = list(base_qs.values_list("pk", flat=True))
    total_dirs = len(all_pks)
    start_count = total_dirs
    print(f"Starting Directory Count: {start_count}")
    print(f"Found {total_dirs} directories to verify (chunked mode)...")

    # Apply max_count limit if specified
    if max_count > 0:
        all_pks = all_pks[:max_count]
        total_dirs = len(all_pks)
        print(f"Limiting to {max_count} directories...")

    print("Starting Scan")
    processed_count = 0
    deleted_count = 0
    changed_count = 0
    scan_start = time.time()

    # Process in chunks
    for i in range(0, len(all_pks), BULK_UPDATE_BATCH_SIZE):
        chunk_pks = all_pks[i : i + BULK_UPDATE_BATCH_SIZE]

        deleted_count, changed_count = _process_directory_verification_chunk(chunk_pks, deleted_count, changed_count)

        processed_count += len(chunk_pks)

        # Progress indicator
        if processed_count % 1000 == 0 or processed_count == total_dirs:
            elapsed = time.time() - scan_start
            rate = processed_count / elapsed if elapsed > 0 else 0
            print(f"Processed {processed_count}/{total_dirs} directories ({rate:.1f} dirs/sec)...")

        # Close connections after each chunk
        close_old_connections()

    end_count = DirectoryIndex.objects.count()
    print("-" * 30)
    print(f"Verification complete: Deleted {deleted_count} directories, flagged {changed_count} changed directories")
    print(f"Starting Count: {start_count}, Ending Count: {end_count}, Difference: {start_count - end_count}")

    # Check for unlinked parents
    print("-" * 30)
    print("Checking for unlinked parents")
    # Fetch paths directly — len() gives the count for free, avoiding a separate COUNT(*).
    # CRITICAL: Order by fqpndirectory to process parents before children.
    unlinked_paths = list(
        DirectoryIndex.objects.filter(parent_directory__isnull=True)
        .exclude(fqpndirectory=albums_root)
        .order_by("fqpndirectory")
        .values_list("fqpndirectory", flat=True)
    )
    unlinked_count = len(unlinked_paths)
    print(f"Found {unlinked_count} directories with no parents")

    if unlinked_count > 0:
        fixed_count = 0

        for i in range(0, len(unlinked_paths), BULK_UPDATE_BATCH_SIZE):
            chunk_paths = unlinked_paths[i : i + BULK_UPDATE_BATCH_SIZE]

            for path in chunk_paths:
                print(f"Fixing Parent directory for {path}")
                DirectoryIndex.add_directory(path)
                fixed_count += 1

            close_old_connections()

        print(f"Fixed {fixed_count} unlinked parent directories")

    add_directories(max_count=max_count, start_path=start_path)

    # Invalidate empty directories after all verification operations
    print("-" * 30)
    print("Invalidating empty directories (after verification)...")
    invalidate_empty_directories(start_path=start_path, verbose=True)

    # Final statistics
    total_time = time.time() - start_time
    print("=" * 60)
    print("Directory verification complete")
    print(f"  Total time: {total_time:.1f} seconds")
    print(f"  Directories processed: {processed_count}")
    print(f"  Directories deleted: {deleted_count}")
    print(f"  Directories changed: {changed_count}")
    print("=" * 60)


def _process_verify_files_chunk(
    directory_pks: list[int],
    processed_count: int,
    start_time: float,
) -> int:
    """
    Flag a chunk of directories for rescanning, then rescan them.

    update_database_from_disk() skips a directory that is not flagged. One
    chunk is flagged at a time, so an interrupted run leaves at most one
    chunk flagged.

    Args:
        directory_pks: List of DirectoryIndex primary keys to process
        processed_count: Current count of directories processed
        start_time: Start time for rate calculations

    Returns:
        Updated processed_count
    """
    DirectoryIndex.objects.filter(pk__in=directory_pks).update(cache_invalidated=True, cache_lastscan=time.time())
    loaded_at = time.time()
    directories = list(DirectoryIndex.objects.select_related("parent_directory").filter(pk__in=directory_pks).order_by("fqpndirectory"))
    unchanged: list[DirectoryIndex] = []

    try:
        for directory in directories:
            update_database_from_disk(directory, unchanged=unchanged)
            processed_count += 1

            # Progress indicator every 500 directories
            if processed_count % 500 == 0:
                elapsed = time.time() - start_time
                rate = processed_count / elapsed if elapsed > 0 else 0
                print(f"\tProcessed {processed_count} directories ({rate:.1f} dirs/sec)...")
    finally:
        DirectoryIndex.mark_scanned_in_bulk(unchanged, loaded_at)

    return processed_count


def verify_files(start_path: str | None = None, max_count: int = 0):
    """
    Compare every directory in the database with the filesystem and perform cleanup.

    Every directory is rescanned, whether or not it is flagged, so this finds
    files added, removed or edited while no watcher was running. add_files()
    rescans only flagged directories and is faster.

    - Deletes orphaned FileIndex records (where home_directory is None)
    - Adds, updates and removes FileIndex records to match each directory
    - Adds and flags new subdirectories; add_files() then scans their files

    Nothing is changed when the starting directory is not on disk, as when its
    drive is not mounted.

    Uses chunked PK processing to avoid loading all directories into memory.
    Includes timing statistics and batch processing for efficiency.

    Args:
        start_path: Starting directory path to verify from (default: ALBUMS_PATH/albums)
        max_count: Maximum number of directories to process (0 = unlimited)

    Returns:
        None
    """
    print("=" * 60)
    print("Verifying files in database against filesystem")
    print("=" * 60)
    if resolve_albums_root(start_path) is None:
        return
    overall_start = time.time()

    # Invalidate directories containing files with NULL SHA256
    invalidate_directories_with_null_sha256(start_path=start_path)

    # Delete orphaned FileIndex records (where home_directory is None)
    print("-" * 60)
    print("Checking for orphaned FileIndex records (home_directory=None)...")
    orphaned_deleted, _ = FileIndex.objects.filter(home_directory=None).delete()
    if orphaned_deleted > 0:
        print(f"  ✓ Deleted {orphaned_deleted} orphaned FileIndex records")
    else:
        print("  ✓ No orphaned FileIndex records found")
    print("-" * 60)

    print("Checking for invalid files in Database")
    start_count = FileIndex.objects.count()
    print(f"\tStarting File Count: {start_count}")

    # Every directory is included: one changed while no watcher was running is not flagged.
    if start_path:
        normalized_start = normalize_fqpn(start_path)
        print(f"\tFiltering directories under: {normalized_start}")
        base_qs = DirectoryIndex.objects.filter(fqpndirectory__startswith=normalized_start).order_by("fqpndirectory")
    else:
        base_qs = DirectoryIndex.objects.order_by("fqpndirectory")

    # Fetch only primary keys (lightweight - avoids loading full objects into memory)
    all_pks = list(base_qs.values_list("pk", flat=True))
    total_dirs = len(all_pks)
    print(f"\tFound {total_dirs} directories to process (chunked mode)...")

    # Apply max_count limit if specified
    if max_count > 0:
        all_pks = all_pks[:max_count]
        total_dirs = len(all_pks)
        print(f"\tLimiting to {max_count} directories...")

    # Process in chunks
    processed_count = 0
    start_time = time.time()

    for i in range(0, len(all_pks), BULK_UPDATE_BATCH_SIZE):
        chunk_pks = all_pks[i : i + BULK_UPDATE_BATCH_SIZE]
        processed_count = _process_verify_files_chunk(chunk_pks, processed_count, start_time)

        # Close connections after each chunk to prevent exhaustion
        close_old_connections()

    # Final statistics
    end_count = FileIndex.objects.count()
    total_time = time.time() - overall_start
    scan_time = time.time() - start_time
    dir_rate = processed_count / scan_time if scan_time > 0 else 0

    print("=" * 60)
    print("File verification complete")
    print(f"  Starting File Count: {start_count}")
    print(f"  Ending File Count: {end_count}")
    print(f"  Difference: {start_count - end_count}")
    print(f"  Directories processed: {processed_count}")
    print(f"  Directory rate: {dir_rate:.1f} dirs/sec")
    print(f"  Total time: {total_time:.1f} seconds")
    print("=" * 60)


def _delete_unused_thumbnails(max_count: int = 0) -> int:
    """
    Delete the thumbnails that no gallery file and no game cover uses.

    A deleted or edited file leaves its thumbnail behind. A thumbnail whose
    SHA256 matches a file that is not linked to it is kept, because
    FileIndex.link_to_thumbnail() links it when the file is next shown.

    Args:
        max_count: Maximum number of thumbnails to delete (0 = unlimited)

    Returns:
        Number of thumbnails deleted
    """
    unused = ThumbnailFiles.objects.filter(
        ~Exists(FileIndex.objects.filter(new_ftnail=OuterRef("pk"))),
        ~Exists(FileIndex.objects.filter(file_sha256=OuterRef("sha256_hash"))),
        ~Exists(Story.objects.filter(cover_thumbnail=OuterRef("pk"))),
    )
    unused_pks = list(unused.values_list("pk", flat=True))
    print(f"Found {len(unused_pks)} thumbnails that no file or game cover uses")
    if max_count > 0:
        unused_pks = unused_pks[:max_count]

    deleted_count = 0
    for pk_chunk in batched(unused_pks, BULK_UPDATE_BATCH_SIZE):
        # Filtering on `unused` again keeps a thumbnail that was linked since the list was read.
        deleted_count += unused.filter(pk__in=pk_chunk).delete()[0]
        close_old_connections()
    return deleted_count


def verify_thumbnails(max_count: int = 0):
    """
    Delete unused thumbnails, then find all-white corrupted thumbnails and clear them.

    Finds corrupted thumbnails in two phases:
    1. Database filter: Uses octet_length() to find thumbnails with suspiciously
       small blob sizes (below SMALL_THUMBNAIL_SAFEGUARD_SIZE). All-white JPEGs
       compress to ~700-1300 bytes while real photos are typically 3-15KB+.
    2. PIL validation: Opens only the suspect thumbnails to confirm all-white pixels.

    This avoids loading every thumbnail blob from the database.

    Note: --start is not supported for thumbnail operations because thumbnails are
    content-addressed by SHA256. A corrupted thumbnail affects all files with the
    same hash, regardless of directory location.

    Args:
        max_count: Maximum number of unused thumbnails to delete, and of suspect
            thumbnails to check (0 = unlimited)

    Returns:
        None
    """
    print("=" * 80)
    print("THUMBNAIL VERIFICATION - Unused and all-white corrupted thumbnails")
    print("=" * 80)
    sys.stdout.flush()

    unused_count = _delete_unused_thumbnails(max_count)
    print(f"Deleted {unused_count} unused thumbnails")

    safeguard_size = settings.SMALL_THUMBNAIL_SAFEGUARD_SIZE
    total_thumbnails = ThumbnailFiles.objects.count()

    # Use octet_length to find suspect thumbnails (small blobs = likely corruption)
    print(f"Total thumbnails in database: {total_thumbnails}")
    print(f"Filtering for suspect thumbnails (small_thumb < {safeguard_size} bytes)...")
    sys.stdout.flush()
    pk_start = time.time()
    suspect_pks = list(
        ThumbnailFiles.objects.annotate(blob_size=Length("small_thumb"))
        .filter(blob_size__gt=0, blob_size__lt=safeguard_size)
        .values_list("pk", flat=True)
    )
    suspect_count = len(suspect_pks)
    pk_time = time.time() - pk_start
    print(f"Found {suspect_count} suspect thumbnails out of {total_thumbnails} ({pk_time:.1f}s)")
    sys.stdout.flush()

    if max_count > 0:
        suspect_pks = suspect_pks[:max_count]
        print(f"Limiting to {max_count} thumbnails...")

    # Track directories that need invalidation (only store IDs, not objects)
    directories_to_invalidate: set[int] = set()
    batch_counter = 0
    corrupted_count = 0
    chunk_size = 100  # Load blob data in small chunks
    start_time = time.time()

    print(f"\nPhase 2: Validating {len(suspect_pks)} suspect thumbnails with PIL...")
    print("-" * 80)
    sys.stdout.flush()

    # Process suspect PKs in chunks
    for pk_chunk in batched(suspect_pks, chunk_size):
        # Load only needed fields for this chunk
        thumbnails = list(ThumbnailFiles.objects.filter(pk__in=pk_chunk).only("id", "sha256_hash", "small_thumb"))

        # Single query per chunk: map sha256 -> a FileIndex name, shown if corrupted.
        fileindex_names: dict[str, str] = {
            sha: name
            for sha, name in FileIndex.objects.filter(file_sha256__in=[t.sha256_hash for t in thumbnails]).values_list("file_sha256", "name")
            if sha is not None
        }

        for thumbnail in thumbnails:
            batch_counter += 1

            try:
                # Shared detector (thumbnails.models) — also handles empty/None blobs.
                # This scan is unconditional; settings.MAC_OPTIMIZATION_WHITECHECK
                # only gates the creation-time check, not this repair pass.
                if is_all_white_thumbnail(thumbnail.small_thumb):
                    corrupted_count += 1
                    thumbnail_sha = thumbnail.sha256_hash or "none"
                    fi_name = fileindex_names.get(thumbnail_sha, "unknown")
                    print(f"  Found potential issue: SHA256={thumbnail_sha[:16]}... file={fi_name}")

                    # Invalidate immediately
                    with transaction.atomic():
                        thumbnail.invalidate_thumb()
                        thumbnail.save(update_fields=["small_thumb", "large_thumb"])

                        # Get files using this thumbnail and collect directory IDs only
                        file_dir_ids = (
                            FileIndex.objects.filter(file_sha256=thumbnail.sha256_hash)
                            .exclude(home_directory__isnull=True)
                            .values_list("home_directory_id", flat=True)
                        )
                        directories_to_invalidate.update(file_dir_ids)

                    print("      Invalidated thumbnail")

            # OSError covers PIL failing to decode a stored thumbnail.
            except (DatabaseError, OSError) as e:
                print(f"  Error checking thumbnail {thumbnail.sha256_hash}: {e}")
                sys.stdout.flush()
                continue

        # Close connections after each chunk to prevent exhaustion
        close_old_connections()

    elapsed = time.time() - start_time
    rate = batch_counter / elapsed if elapsed > 0 else 0

    print("-" * 80)
    print(f"Scan complete: {batch_counter} suspect thumbnails validated in {elapsed:.1f}s ({rate:.1f}/sec)")
    print(f"  (filtered from {total_thumbnails} total using blob size < {safeguard_size} bytes)")
    print(f"Found and fixed {corrupted_count} corrupted white thumbnails")

    if corrupted_count == 0:
        print("No corrupted thumbnails found.")
        return

    print("-" * 80)
    print(f"Invalidated {corrupted_count} thumbnails")

    if directories_to_invalidate:
        print(f"\nMarking {len(directories_to_invalidate)} directories as invalidated...")
        print("-" * 80)

        directory_counter = 0
        total_dirs = len(directories_to_invalidate)

        # Convert directory IDs to list for chunked processing
        dir_ids_list = list(directories_to_invalidate)

        # Process in chunks using bulk operations instead of per-directory queries.
        # Each chunk does 2 SQL statements (1 bulk UPDATE for thumbnails, 1 bulk
        # UPDATE for the invalidation flags) instead of 2N individual queries.
        for i in range(0, len(dir_ids_list), BULK_UPDATE_BATCH_SIZE):
            chunk_ids = dir_ids_list[i : i + BULK_UPDATE_BATCH_SIZE]

            # Fetch directory objects — need dir_fqpn_sha256 for cache eviction
            directories = list(DirectoryIndex.objects.filter(pk__in=chunk_ids).only("pk", "dir_fqpn_sha256", "fqpndirectory"))

            now = time.time()

            with transaction.atomic():
                # Batch 1: Invalidate all directory thumbnails in one UPDATE
                # Equivalent to calling directory.invalidate_thumb() on each,
                # but without N individual UPDATE statements.
                DirectoryIndex.objects.filter(pk__in=chunk_ids).update(
                    thumbnail=None,
                    is_generic_icon=False,
                )

                # Batch 2: Mark all as invalidated in one UPDATE.
                DirectoryIndex.objects.filter(pk__in=chunk_ids).update(
                    cache_invalidated=True,
                    cache_lastscan=now,
                )

            # Evict stale entries from the in-process LRU cache.
            # This mirrors invalidate_thumb()'s cache pop but in a loop — there's
            # no bulk API for cachetools LRU caches.
            for directory in directories:
                directoryindex_cache.pop(hashkey(directory.dir_fqpn_sha256), None)

            directory_counter += len(directories)
            if directory_counter <= 5 or directory_counter % BULK_UPDATE_BATCH_SIZE == 0 or directory_counter == total_dirs:
                print(f"  Invalidated {directory_counter}/{total_dirs} directories")

            close_old_connections()

        print("-" * 80)
        print(f"Marked {len(directories_to_invalidate)} directories for regeneration")

    print("\n" + "=" * 80)
    print("SUMMARY:")
    print(f"  - Total thumbnails in database: {total_thumbnails}")
    print(f"  - Suspect thumbnails (blob < {safeguard_size} bytes): {suspect_count}")
    print(f"  - Corrupted thumbnails found and fixed: {corrupted_count}")
    print(f"  - Unused thumbnails deleted: {unused_count}")
    print(f"  - Directories marked for regeneration: {len(directories_to_invalidate)}")
    print("=" * 80)
    print("\nThumbnail verification complete!")
    print("Corrupted thumbnails will be regenerated on next access.")


def _remake_if_rotated(file: FileIndex) -> bool:
    """Remake the stored thumbnails of an image that is stored rotated; return True if they were remade.

    The new thumbnails replace the old ones in one UPDATE, so the image is never without one.
    """
    if not has_rotation(file.full_filepathname):
        return False
    images = create_thumbnails_from_path(
        file.full_filepathname,
        settings.IMAGE_SIZE,
        output="JPEG",
        quality=settings.PIL_IMAGE_QUALITY,
        backend="auto",
    ).images
    with transaction.atomic():
        ThumbnailFiles.objects.filter(sha256_hash=file.file_sha256).update(
            small_thumb=images["small"],
            large_thumb=images["large"],
        )
    return True


def fix_rotated_thumbnails(start_path: str | None = None, max_count: int = 0) -> None:
    """
    Remake the thumbnails of every image whose EXIF data says it is stored rotated or mirrored.

    Reads the header of every image that has a thumbnail, so a run takes as
    long as opening each of those files once. Every rotated image is remade on
    every run, including one whose thumbnail is already upright.

    Args:
        start_path: Only check images in or below this directory (default: all)
        max_count: Maximum number of images to check (0 = unlimited)
    """
    print("=" * 60)
    print("Remaking the thumbnails of rotated images")
    print("=" * 60)
    if resolve_albums_root(start_path) is None:
        return

    files = FileIndex.objects.filter(
        delete_pending=False,
        is_generic_icon=False,
        filetype__is_image=True,
        new_ftnail__small_thumb__isnull=False,
    )
    if start_path:
        files = files.filter(home_directory__fqpndirectory__startswith=normalize_fqpn(start_path))
    file_pks = list(files.order_by("home_directory__fqpndirectory", "name").values_list("pk", flat=True))
    if max_count > 0:
        file_pks = file_pks[:max_count]
    print(f"Checking {len(file_pks)} images...")

    checked_count = unreadable_count = 0
    remade_shas: set[str | None] = set()
    start_time = time.time()

    for pk_chunk in batched(file_pks, BULK_UPDATE_BATCH_SIZE):
        chunk = FileIndex.objects.select_related("home_directory").filter(pk__in=pk_chunk)
        for file in chunk.order_by("home_directory__fqpndirectory", "name"):
            checked_count += 1
            if file.file_sha256 in remade_shas:
                continue
            try:
                if _remake_if_rotated(file):
                    remade_shas.add(file.file_sha256)
            # Pillow raises SyntaxError for some damaged files, and DecompressionBombError for oversized ones.
            except (OSError, ValueError, SyntaxError, MediaProcessingError, Image.DecompressionBombError) as e:
                unreadable_count += 1
                print(f"  Could not check {file.full_filepathname}: {e}")
        close_old_connections()
        if checked_count % 5000 == 0:
            rate = checked_count / (time.time() - start_time)
            print(f"  Checked {checked_count}/{len(file_pks)} images ({rate:.1f}/sec), {len(remade_shas)} remade...")
            sys.stdout.flush()

    print(f"Checked {checked_count} images in {time.time() - start_time:.1f}s")
    print(f"  Thumbnails remade: {len(remade_shas)}")
    print(f"  Images that could not be read: {unreadable_count}")


def _report_story_verification(result: tuple[int, int, int]) -> None:
    """Print a summary line for verify_stories()'s result, if anything changed.

    Args:
        result: (tombstoned_count, restored_count, refreshed_count), as
            returned by interactive_fiction.ingestion.verify_stories().

    Returns:
        None.
    """
    tombstoned, restored, refreshed = result
    if tombstoned or restored or refreshed:
        print(f"Interactive Fiction: {tombstoned} tombstoned, {restored} restored, {refreshed} refreshed")


def _check_links(start_path: str | None, list_broken: bool) -> None:
    """Repair the link files under start_path and print what was found.

    Args:
        start_path: Normalized --start path, or None for the whole albums tree.
        list_broken: Whether to name each broken link as well as count them.
    """
    result = repair_links(start_path=start_path)
    print(f"Link files: {result.checked} checked, {len(result.repointed)} repaired, {len(result.broken)} broken")
    for link_path, _, target in result.repointed:
        print(f"    repaired {link_path} → {target}")
    if list_broken:
        for link_path in result.broken:
            print(f"    broken {link_path}")


def _scan_covers_games(start_path: str | None) -> bool:
    """Return True if a scan from start_path reaches any part of the games folder.

    Args:
        start_path: Normalized --start path, or None for the whole albums tree.
    """
    if start_path is None:
        return True
    games_root = normalize_fqpn(os.path.join(DirectoryIndex.get_albums_root(), "interactive_fiction"))
    return games_root.startswith(start_path) or start_path.startswith(games_root)


def _report_story_ingestion(ingested: int) -> None:
    """Print a summary line for ingest_stories()'s result, if any game was found.

    Args:
        ingested: The number of games whose Story row is up to date, as
            returned by interactive_fiction.ingestion.ingest_stories().

    Returns:
        None.
    """
    if ingested:
        print(f"Interactive Fiction: {ingested} game(s) up to date")


def _validated_start_path(start_path: str) -> str:
    """Return --start normalized, for every operation to use.

    Raises:
        CommandError: If it is outside the albums root, missing, or not a directory.
    """
    # Normalize the provided path
    normalized_start_path = normalize_fqpn(start_path)

    # Ensure the start_path is within the albums directory
    if not DirectoryIndex.is_in_albums_tree(normalized_start_path):
        raise CommandError(
            f"Invalid --start path: '{start_path}'\n"
            f"The path must be within the albums directory: '{DirectoryIndex.get_albums_root()}'\n"
            f"Normalized path provided: '{normalized_start_path}'"
        )

    # Ensure the path exists
    if not os.path.exists(normalized_start_path):
        raise CommandError(f"Invalid --start path: '{start_path}'\n" f"The directory does not exist: '{normalized_start_path}'")

    # Ensure it's a directory
    if not os.path.isdir(normalized_start_path):
        raise CommandError(f"Invalid --start path: '{start_path}'\n" f"The path is not a directory: '{normalized_start_path}'")

    return normalized_start_path


class Command(BaseCommand):
    """
    Django management command for file system integrity and maintenance.

    Provides various scanning and validation operations for the QuickBBS gallery
    database to ensure consistency with the file system.
    """

    help = "Perform a Directory Validation/Integrity Scan"

    def add_arguments(self, parser):
        """Register the scan operation flags and their shared options.

        Operations (combinable): --verify_directories, --verify_files,
        --add_directories, --add_files, --add_thumbnails, --verify_thumbnails,
        --fix_rotated_thumbnails.
        Shared options: --max_count (record limit), --start (path filter;
        not supported by --add_thumbnails and --verify_thumbnails).

        Args:
            parser: The argparse parser supplied by Django.
        """
        parser.add_argument(
            "--verify_directories",
            action="store_true",
            help=(
                "Compare every directory with the disk: remove the ones that are gone, add new ones, and flag changed ones for "
                "rescanning. Finds changes made while the web server was stopped. Includes --add_directories"
            ),
        )
        parser.add_argument(
            "--verify_files",
            action="store_true",
            help=(
                "Rescan every directory in the database and add, update or remove files to match the disk. "
                "Finds changes made while the web server was stopped. Slower than --add_files"
            ),
        )
        parser.add_argument(
            "--add_directories",
            action="store_true",
            help=(
                "Add directories that are missing from the database, flagged for rescanning. "
                "Use --verify_directories to also find removed and changed directories"
            ),
        )
        parser.add_argument(
            "--add_files",
            action="store_true",
            help=(
                "Rescan only the directories flagged for rescanning, by the web server or by an earlier scan, and add, update or "
                "remove their files. Use --verify_files to check every directory. "
                "Ingests games when --start is absent or covers interactive_fiction"
            ),
        )
        parser.add_argument(
            "--add_thumbnails",
            action="store_true",
            help="Scan FileIndex for files missing thumbnails and generate them (images, videos, PDFs)",
        )
        parser.add_argument(
            "--verify_thumbnails",
            action="store_true",
            help=(
                "Delete the thumbnails that no file or game cover uses, then clear all-white corrupted "
                "thumbnails and mark their directories for regeneration"
            ),
        )
        parser.add_argument(
            "--fix_rotated_thumbnails",
            action="store_true",
            help="Open every image and remake the thumbnails of those stored rotated, which older versions showed sideways",
        )
        parser.add_argument(
            "--max_count",
            type=int,
            default=0,
            help="Maximum number of records to process (0 = unlimited). Used with all scan operations.",
        )
        parser.add_argument(
            "--start",
            type=str,
            default=None,
            help=(
                "Starting directory path to filter operations (default: ALBUMS_PATH/albums). "
                "Used with --verify_directories, --verify_files, --add_directories, --add_files, --fix_rotated_thumbnails. "
                "NOT supported for --add_thumbnails and --verify_thumbnails (thumbnails are content-addressed)."
            ),
        )

        parser.add_argument(
            "--dir",
            action="store_true",
            help="Scan directories for importation",
        )
        # parser.add_argument(
        #     "--files",
        #     action="store_true",
        #     help="Scan Files for importation",
        # )

    def handle(self, *args, **options):
        """Run the requested scan operations in a fixed order.

        Deletes delete_pending FileIndex records first, validates --start
        (must be an existing directory under the albums root), then runs each
        requested operation: verify_directories, verify_files,
        add_directories, add_files, add_thumbnails, verify_thumbnails,
        fix_rotated_thumbnails.
        With a directory or file operation, link files are checked and
        repaired before the first operation, and again after the last one,
        when directories added by the scan exist.

        Args:
            *args: Unused positional arguments from Django.
            **options: Parsed command-line options.

        Raises:
            CommandError: If --start is outside the albums root, missing,
                or not a directory.
        """
        # Clean up stale records before any scan operation
        deleted_count, _ = FileIndex.objects.filter(delete_pending=True).delete()
        if deleted_count:
            print(f"Deleted {deleted_count} records marked as delete_pending")

        max_count = options.get("max_count", 0)
        start_path = options.get("start")

        if start_path:
            start_path = _validated_start_path(start_path)

        scans_directories_or_files = any(options[name] for name in _DIRECTORY_AND_FILE_OPERATIONS)
        if scans_directories_or_files:
            _check_links(start_path, list_broken=False)

        if options["verify_directories"]:
            verify_directories(start_path=start_path, max_count=max_count)
        if options["verify_files"]:
            verify_files(start_path=start_path, max_count=max_count)
            _report_story_verification(verify_stories())
        # verify_directories() has already added the missing directories.
        if options["add_directories"] and not options["verify_directories"]:
            add_directories(max_count=max_count, start_path=start_path)
        if options["add_files"]:
            add_files(max_count=max_count, start_path=start_path)
            # Every bundle is re-read on each ingestion, whatever --start names.
            if _scan_covers_games(start_path):
                _report_story_ingestion(ingest_stories())
        if options["add_thumbnails"]:
            add_thumbnails(max_count=max_count)
        if options["verify_thumbnails"]:
            verify_thumbnails(max_count=max_count)
        if options["fix_rotated_thumbnails"]:
            fix_rotated_thumbnails(start_path=start_path, max_count=max_count)

        if scans_directories_or_files:
            _check_links(start_path, list_broken=True)
