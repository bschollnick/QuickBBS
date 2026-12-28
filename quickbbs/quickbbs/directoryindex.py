"""
DirectoryIndex Model - Master index for directories in the filesystem

Requires Django 6.1+: the FK fields below use `models.DB_CASCADE` /
`models.DB_SET_NULL`, DB-enforced `ON DELETE` constraints added in Django 6.1.
They don't exist on Django 6.0 or earlier. Downgrading would mean switching
these back to the classic `models.CASCADE` / `models.SET_NULL` (app-level,
not DB-enforced) and regenerating migrations.
"""

from __future__ import annotations

# Direct imports (replacing re-exports from .models)
import logging
import os
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, overload
from urllib.parse import quote, unquote

from cachetools import cached, cachedmethod
from cachetools.keys import hashkey
from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.core.signals import setting_changed
from django.db import DatabaseError, close_old_connections, models, transaction
from django.db.models import Case, Count, Q, Value, When
from django.db.models.query import QuerySet
from django.dispatch import receiver
from django.urls import reverse

from filetypes.models import filetypes, get_ftype_dict
from frontend.file_listings import return_disk_listing_sync
from quickbbs.common import (
    DIR_SORT_MATRIX,
    SORT_MATRIX,
    _batch_compute_file_shas,
    get_dir_sha,
    normalize_fqpn,
    normalize_string_title,
)
from quickbbs.MonitoredCache import create_cache
from quickbbs.natsort_model import NaturalSortField
from quickbbs.quickbbs_settings import get_directory_cover_queries

logger = logging.getLogger(__name__)

# Async-safe caches for database object lookups
directoryindex_cache = create_cache(settings.DIRECTORYINDEX_CACHE_SIZE, "directoryindex", monitored=settings.CACHE_MONITORING)

# Directory pk -> the cache_lastscan value this process's cached data was built
# from. See drop_outdated_caches().
_scan_times_seen = create_cache(settings.DIRECTORYINDEX_CACHE_SIZE, "directory_scan_times")

# Separate cache for get_view_url() — keyed by DirectoryIndex instance (hashes to PK).
# fqpndirectory never changes for a given directory so this cache never needs invalidation.
# Kept separate from directoryindex_cache to avoid key-type confusion with SHA-based keys.
get_view_url_cache = create_cache(settings.GET_VIEW_URL_CACHE_SIZE, "get_view_url", monitored=settings.CACHE_MONITORING)

# These caches live in quickbbs.cache_registry (shared across apps).
# Imported here for use by @cached decorators on get_distinct_file_shas(),
# get_all_file_shas(), get_dir_counts(), get_file_counts(), and
# get_ordered_sibling_dirs().
# Must come after module-level cache creation above to avoid a cyclic import.
from quickbbs.cache_registry import (  # noqa: E402  # pylint: disable=wrong-import-position
    all_files_shas_cache,
    clear_layout_cache_for_directories,
    dir_counts_cache,
    distinct_files_cache,
    file_counts_cache,
    sibling_dirs_cache,
)

if TYPE_CHECKING:
    from django.contrib.auth.models import _AnyUser
    from django.db.models.fields.related_descriptors import RelatedManager

    from .fileindex import FileIndex

# Cyclic import: .fileindex imports from .directoryindex, so this must come
# after the module-level cache initialisation above.
from .fileindex import (  # noqa: E402  # pylint: disable=wrong-import-position
    FILEINDEX_SR_FILETYPE,
    FILEINDEX_SR_FILETYPE_VIRTUAL,
    clear_fileindex_caches,
)

# =============================================================================
# DIRECTORYINDEX SELECT_RELATED CONSTANTS
# Colocated with DirectoryIndex class for use by class methods and external callers
# See related_fetches.md for usage details
# NOTE: Using tuples (not lists) so they can be used as cache keys (hashable)
# =============================================================================

# For directory listing display
DIRECTORYINDEX_SR_FILETYPE_THUMB = ("filetype", "thumbnail")

# Full - gallery with navigation
DIRECTORYINDEX_SR_FILETYPE_THUMB_PARENT = ("filetype", "thumbnail", "parent_directory")

# For parent navigation only
DIRECTORYINDEX_SR_PARENT = ("parent_directory",)


def drop_outdated_caches(directories: Iterable[DirectoryIndex]) -> None:
    """
    Drop this process's cached data for directories that have changed since it was built.

    Every scan and invalidation writes cache_lastscan, whichever server process
    does it, so a different value means the cached data may be out of date. A
    directory with no recorded value is treated as changed.

    Args:
        directories: Records just read from the database.
    """
    outdated = [directory for directory in directories if _scan_times_seen.get(directory.pk) != directory.cache_lastscan]
    if not outdated:
        return
    for directory in outdated:
        directoryindex_cache.pop(hashkey(directory.dir_fqpn_sha256), None)
    clear_layout_cache_for_directories({directory.pk for directory in outdated})
    for directory in outdated:
        _scan_times_seen[directory.pk] = directory.cache_lastscan


def drop_outdated_caches_for_sha(dir_sha256: str) -> None:
    """
    Check one directory and its parent, with one query, and drop cached data that is out of date.

    The parent is included because its cached list supplies the previous and
    next links. Call this before reading the directory to serve a page.

    Args:
        dir_sha256: The SHA256 hash of the directory's fully qualified pathname
    """
    directory = (
        DirectoryIndex.objects.filter(dir_fqpn_sha256=dir_sha256, delete_pending=False)
        .select_related(*DIRECTORYINDEX_SR_PARENT)
        .only("dir_fqpn_sha256", "cache_lastscan", "parent_directory__dir_fqpn_sha256", "parent_directory__cache_lastscan")
        .first()
    )
    if directory is None:
        directoryindex_cache.pop(hashkey(dir_sha256), None)
        return
    drop_outdated_caches([directory] if directory.parent_directory is None else [directory, directory.parent_directory])


def _clear_directoryindex_cache(directories: list[DirectoryIndex]) -> None:
    """
    Clear directoryindex_cache entries for invalidated directories.

    When directories are invalidated, their cached DirectoryIndex objects must
    be removed from the LRU cache to prevent stale is_cached checks — the
    cached instances hold a cache_invalidated snapshot that goes stale the
    moment the invalidation UPDATE lands. The cache key is the directory's
    SHA256 hash; cached values are (found, DirectoryIndex) tuples, so any
    still-cached record is refreshed so held references see the new state.

    Args:
        directories: List of DirectoryIndex objects that were invalidated.
    """
    removed: dict[int, DirectoryIndex] = {}
    for directory in directories:
        cached_entry = directoryindex_cache.pop(hashkey(directory.dir_fqpn_sha256), None)
        if cached_entry is not None:
            _, record = cached_entry
            removed[record.pk] = record

    _refresh_records(removed)
    logger.debug("Cleared %d DirectoryIndex cache entries for %d directories", len(removed), len(directories))


def _refresh_records(records: dict[int, DirectoryIndex]) -> None:
    """Reload records (keyed by pk) with one query, as refresh_from_db() would; a deleted row is left as it is."""
    if not records:
        return
    for pk, current in DirectoryIndex.objects.in_bulk(records).items():
        record = records[pk]
        for field in DirectoryIndex._meta.concrete_fields:
            setattr(record, field.attname, getattr(current, field.attname))
            if isinstance(field, models.ForeignKey) and field.is_cached(record):
                field.delete_cached_value(record)


class DirectoryIndex(models.Model):
    """
    The master index for directories/folders in the gallery filesystem.

    One row per directory under the albums root, keyed by the normalized
    fully qualified pathname (`fqpndirectory`, unique) and its SHA256
    (`dir_fqpn_sha256`, unique — the identifier used in URLs). Rows form a
    tree via the self-referential `parent_directory` foreign key, and
    `thumbnail` points at the FileIndex record serving as the cover image.

    Example:
        >>> success, directory = DirectoryIndex.add_directory(
        ...     "/volumes/gallery/albums/cats/"
        ... )
        >>> success
        True
        >>> directory.fqpndirectory
        '/volumes/gallery/albums/cats/'
    """

    _albums_prefix = None
    _albums_root = None

    @classmethod
    def forget_albums_paths(cls) -> None:
        """Drop the cached albums prefix and root so the next call rereads ALBUMS_PATH."""
        cls._albums_prefix = None
        cls._albums_root = None

    @classmethod
    def get_albums_prefix(cls) -> str:
        """Return the lowercased albums path prefix (cached at class level)."""
        if cls._albums_prefix is None:
            cls._albums_prefix = settings.ALBUMS_PATH.lower() + r"/albums/"
        return cls._albums_prefix

    @classmethod
    def get_albums_root(cls) -> str:
        """Return the normalized albums root path (cached at class level)."""
        if cls._albums_root is None:
            cls._albums_root = normalize_fqpn(os.path.join(settings.ALBUMS_PATH, "albums"))
        return cls._albums_root

    @staticmethod
    def is_in_albums_tree(candidate_path: str, albums_root: str | None = None) -> bool:
        """Return True if candidate_path lies within (or equals) the albums root.

        Both candidate_path and albums_root are expected already normalized
        (normalize_fqpn output is always lowercase) — this does not
        re-lowercase, by design, so a caller passing a non-normalized path
        fails the check instead of being silently rescued.

        Args:
            candidate_path: Normalized fully qualified pathname to test.
            albums_root: Normalized albums root to compare against; defaults
                to DirectoryIndex.get_albums_root().

        Returns:
            True if candidate_path is within the albums root tree.
        """
        root = albums_root if albums_root is not None else DirectoryIndex.get_albums_root()
        return candidate_path.startswith(root)

    # True fqpn name. Always stored lowercase — normalize_fqpn() lowercases
    # every path before it reaches this field, so comparisons/lookups against
    # it never need __iexact.
    fqpndirectory = models.CharField(db_index=True, max_length=384, default="", unique=True, blank=True)

    dir_fqpn_sha256 = models.CharField(
        blank=True,
        unique=True,
        null=True,
        default=None,
        max_length=64,
    )  # sha of the directory fqpn (unique=True creates index; also in Meta composite index). hashlib hexdigest — always lowercase hex.

    parent_directory = models.ForeignKey(
        "self",
        db_index=True,
        on_delete=models.DB_SET_NULL,
        null=True,
        default=None,
        related_name="parent_dir",
    )
    # lastscan/lastmod are never filtered standalone (sorts always follow a
    # parent_directory filter), so they carry no index.
    lastscan = models.FloatField(default=None)  # Stored as Unix TimeStamp (ms)
    lastmod = models.FloatField(default=None)  # Stored as Unix TimeStamp (ms)
    # Cache-watcher scan tracking (merged from cache_watcher.fs_Cache_Tracking).
    # No index on either field:
    # every access path reaches the row via dir_fqpn_sha256 (unique index) or pk,
    # and keeping them unindexed makes watcher-driven UPDATEs HOT-eligible.
    cache_invalidated = models.BooleanField(default=True)  # True = needs rescan
    cache_lastscan = models.FloatField(default=0)  # Unix timestamp of last scan/invalidation write
    # db_index=False: name_sort is only used in ORDER BY after a parent filter.
    name_sort = NaturalSortField(for_field="fqpndirectory", max_length=384, default="", db_index=False)
    is_generic_icon = models.BooleanField(default=False)  # File is to be ignored
    # delete_pending predicates always pair with parent_directory or
    # dir_fqpn_sha256 — covered by the Meta composite indexes.
    delete_pending = models.BooleanField(default=False)  # File is to be deleted,
    filetype = models.ForeignKey(
        filetypes,
        to_field="fileext",
        on_delete=models.DB_CASCADE,
        # db_index=False: every row is ".dir" — an index on a constant is never scanned.
        db_index=False,
        default=".dir",
        related_name="dirs_filetype_data",
    )
    thumbnail = models.ForeignKey(
        "FileIndex",
        on_delete=models.DB_SET_NULL,
        related_name="dir_thumbnail",
        null=True,
        default=None,
    )
    # Reverse relationships
    # From DirectoryIndex.parent_directory (self-referential)
    parent_dir: RelatedManager[DirectoryIndex]
    # From FileIndex.home_directory
    FileIndex_entries: RelatedManager[FileIndex]
    # From FileIndex.virtual_directory
    Virtual_FileIndex: RelatedManager[FileIndex]

    class Meta:
        """Model metadata: composite indexes for parent/SHA lookups and the trigram search index."""

        db_table = "quickbbs_directoryindex"
        verbose_name = "Master Directory Index"
        verbose_name_plural = "Master Directory Index"
        indexes = [
            models.Index(fields=["parent_directory", "delete_pending"]),
            models.Index(fields=["dir_fqpn_sha256", "delete_pending"]),
            # Trigram index: serves search's fqpndirectory__iregex / __icontains
            # (frontend/views.py _regex_search) — previously a ~108 ms seq
            # scan over 52k rows per search query.
            GinIndex(fields=["fqpndirectory"], name="directoryindex_fqpn_trgm_idx", opclasses=["gin_trgm_ops"]),
        ]

    @staticmethod
    def add_directory(fqpn_directory: str, thumbnail: bytes = b"") -> tuple[bool, DirectoryIndex | None]:  # pylint: disable=unused-argument
        """
        Create a new directory entry or update the existing one.

        Args:
            fqpn_directory: The fully qualified pathname for the directory
            thumbnail: thumbnail image to store for the thumbnail/cover art (currently unused)

        Returns:
            Tuple of (success, record). success is True whenever a record was
            created, updated, or found already up to date; (False, None) is
            returned when the directory does not exist on the filesystem
            (stat failure) or lies outside the albums root (rejected — no
            row is ever created for out-of-tree paths).
        """
        # Normalize once and compute SHA once
        fqpn_directory = normalize_fqpn(fqpn_directory)
        dir_sha256 = get_dir_sha(fqpn_directory)

        albums_root = DirectoryIndex.get_albums_root()

        # DirectoryIndex only indexes the albums tree. Out-of-tree paths
        # (masters volumes, traversal escapes) are rejected outright — this
        # is the check for every creation path (watchdog placeholders, web
        # discovery, .link processing, and the parent in add_subdirectories).
        if not DirectoryIndex.is_in_albums_tree(fqpn_directory, albums_root):
            logger.warning("Rejected add_directory outside albums root: %s", fqpn_directory)
            return (False, None)

        # Determine parent directory link
        # Check if this IS the albums root directory - it has no parent
        if fqpn_directory == albums_root:
            parent_dir_link = None
        else:
            # Regular subdirectory - find or create parent
            parent_dir = normalize_fqpn(str(Path(fqpn_directory).parent))

            if DirectoryIndex.is_in_albums_tree(parent_dir, albums_root):
                # Recursively add/update parent to ensure proper parent_directory chain
                # This fixes both missing parents AND parents with NULL parent_directory
                parent_sha = get_dir_sha(parent_dir)
                found, _ = DirectoryIndex.search_for_directory_by_sha(parent_sha)

                if not found:
                    logger.info("Creating parent directory: %s", parent_dir)

                # Always call add_directory to ensure parent has correct parent_directory link.
                # The fast path makes this a no-write cache read when the parent is already
                # correct; update_or_create handles new records and repairs.
                _, parent_dir_link = DirectoryIndex.add_directory(parent_dir)
            else:
                # Parent is outside albums path, don't link it
                parent_dir_link = None

        # Use single stat call for both exists check and mtime
        try:
            stat_info = Path(fqpn_directory).stat()
        except (FileNotFoundError, OSError):
            return (False, None)  # Return None when directory doesn't exist

        # Fast path: skip the write entirely when the stored record already
        # matches the filesystem and its parent link is correct. The
        # unconditional update_or_create below rewrites the row on every call
        # (fresh lastscan, thumbnail and is_generic_icon reset) — parent-chain
        # recursion and link-target resolution were paying that write even
        # when nothing had changed. parent_directory_id is compared (not just
        # assumed) so records with a NULL/incorrect parent link still fall
        # through to update_or_create for repair.
        # search_for_directory_by_sha reads through directoryindex_cache;
        # its entry is popped by the invalidation methods below whenever a
        # scan touches this directory, so a cached lastmod is trustworthy here.
        found, existing = DirectoryIndex.search_for_directory_by_sha(dir_sha256)
        if (
            found
            and existing is not None
            and existing.fqpndirectory == fqpn_directory
            and existing.lastmod == stat_info.st_mtime
            and existing.parent_directory_id == (parent_dir_link.pk if parent_dir_link else None)
        ):
            return True, existing

        defaults = DirectoryIndex._row_values(fqpn_directory, parent_dir_link, stat_info.st_mtime)

        # Use update_or_create with dir_fqpn_sha256 as the unique lookup field
        new_rec, created = DirectoryIndex.objects.update_or_create(
            dir_fqpn_sha256=defaults["dir_fqpn_sha256"],
            defaults=defaults,
            create_defaults=defaults,
        )
        # The write leaves any cached copy of this record stale — pop it so
        # the fast path above compares against the fresh row on the next call
        # instead of falling through to a redundant rewrite.
        directoryindex_cache.pop(hashkey(dir_sha256), None)
        if created and parent_dir_link is not None:
            # The parent's cached subdirectory lists and counts lack the new row.
            clear_layout_cache_for_directories({parent_dir_link.pk})
        return True, new_rec

    @staticmethod
    def _row_values(fqpn_directory: str, parent: DirectoryIndex | None, lastmod: float) -> dict[str, Any]:
        """Return the field values written when a directory is added or updated."""
        return {
            "fqpndirectory": fqpn_directory,
            "lastmod": lastmod,
            "lastscan": time.time(),
            "filetype": filetypes.return_filetype(fileext=".dir"),
            "dir_fqpn_sha256": get_dir_sha(fqpn_directory),
            "parent_directory": parent,
            "is_generic_icon": False,
            "thumbnail": None,
        }

    @staticmethod
    def add_subdirectories(parent_path: str, subdirectory_paths: Iterable[str]) -> list[DirectoryIndex]:
        """
        Create or update the entries for several subdirectories of one directory.

        Equivalent to calling add_directory() for each path, with one INSERT
        for all of them. The parent is added or updated by add_directory(). A
        path that does not resolve to a direct child of parent_path, such as a
        symlink, is passed to add_directory().

        Args:
            parent_path: Pathname of the directory that holds the subdirectories.
            subdirectory_paths: Pathnames of the subdirectories.

        Returns:
            The records written. A path that is missing from the filesystem or
            outside the albums root has no record.
        """
        parent_path = normalize_fqpn(parent_path)
        # Sorted so that concurrent calls lock rows in the same order.
        paths = sorted({normalize_fqpn(path) for path in subdirectory_paths})
        children = [path for path in paths if str(Path(path).parent) + os.sep == parent_path]
        records: list[DirectoryIndex] = []
        for path in set(paths).difference(children):
            _, record = DirectoryIndex.add_directory(path)
            if record is not None:
                records.append(record)

        if not children:
            return records
        _, parent = DirectoryIndex.add_directory(parent_path)
        if parent is None:
            return records

        new_rows: list[dict[str, Any]] = []
        for path in children:
            try:
                new_rows.append(DirectoryIndex._row_values(path, parent, Path(path).stat().st_mtime))
            except OSError:
                continue
        if not new_rows:
            return records

        with transaction.atomic():
            written = DirectoryIndex.objects.bulk_create(
                [DirectoryIndex(**row) for row in new_rows],
                batch_size=settings.DIRECTORY_SYNC_BATCH_SIZE,
                update_conflicts=True,
                unique_fields=["dir_fqpn_sha256"],
                update_fields=[*(name for name in new_rows[0] if name != "dir_fqpn_sha256"), "name_sort"],
            )
        for record in written:
            directoryindex_cache.pop(hashkey(record.dir_fqpn_sha256), None)
        return records + written

    def invalidate_thumb(self) -> None:
        """
        Invalidate the thumbnail for the directory.  This is used when the directory
        is deleted, and the thumbnail is no longer valid.

        Also clears the cover_image flag on any of this directory's files so the
        next get_cover_image() call re-runs filename-priority selection instead
        of short-circuiting to the previously flagged cover.

        Uses QuerySet.update() for efficient database-level UPDATE without
        model serialization overhead.

        Returns:
            None
        """
        DirectoryIndex.objects.filter(pk=self.pk).update(thumbnail=None, is_generic_icon=False)
        self.FileIndex_entries.filter(cover_image=True).update(cover_image=False)
        # Refresh local instance to reflect DB state
        self.thumbnail = None
        self.is_generic_icon = False

        # Clear LRUCache entry for this directory to avoid serving stale cached data
        directoryindex_cache.pop(hashkey(self.dir_fqpn_sha256), None)

    @property
    def virtual_directory(self) -> str:
        """
        Return the virtual directory name. Alias for ``name`` property.

        Returns:
            String
        """
        return self.name

    @property
    def numdirs(self) -> None:
        """Stub property for template compatibility; always None.

        Lets a template read `.numdirs` without first checking whether it
        holds a DirectoryIndex or a FileIndex.
        """
        return None

    @property
    def numfiles(self) -> None:
        """Stub property for template compatibility; always None.

        Lets a template read `.numfiles` without first checking whether it
        holds a DirectoryIndex or a FileIndex.
        """
        return None

    @property
    def name(self) -> str:
        """
        Return the directory name of the directory.

        Returns:
            String
        """
        return str(Path(self.fqpndirectory).name)

    @property
    def is_cached(self) -> bool:
        """
        Check if this directory's scan cache is valid.

        Reads the cache_invalidated field directly — no relation or extra
        query involved. A freshly created row defaults to
        cache_invalidated=True, so a never-scanned directory reports False.

        Returns:
            True if directory is cached and not invalidated, False otherwise
        """
        return not self.cache_invalidated

    def mark_scanned(self) -> None:
        """
        Record a completed scan: mark this directory's cache entry valid.

        Writes cache_invalidated=False with a fresh cache_lastscan timestamp
        via a pk-targeted UPDATE (no model save, no index maintenance), keeps
        the in-memory instance in sync, and pops the directoryindex_cache
        entry so the next lookup sees the fresh row.
        """
        scan_time = time.time()
        DirectoryIndex.objects.filter(pk=self.pk).update(cache_invalidated=False, cache_lastscan=scan_time)
        self.cache_invalidated = False
        self.cache_lastscan = scan_time
        directoryindex_cache.pop(hashkey(self.dir_fqpn_sha256), None)
        logger.debug("Marked directory scanned: %s", self.fqpndirectory)

    @staticmethod
    def mark_scanned_in_bulk(directories: list[DirectoryIndex], loaded_at: float) -> None:
        """
        Record a completed scan for several directories with one UPDATE.

        A directory invalidated after loaded_at keeps its flag and is rescanned
        on the next pass. Every invalidation writes cache_lastscan, which is
        what the comparison relies on. The instances are not updated.

        Args:
            directories: The directories that were scanned.
            loaded_at: Unix timestamp taken before the directories were loaded.
        """
        if not directories:
            return
        DirectoryIndex.objects.filter(pk__in=[directory.pk for directory in directories], cache_lastscan__lt=loaded_at).update(
            cache_invalidated=False, cache_lastscan=time.time()
        )
        for directory in directories:
            directoryindex_cache.pop(hashkey(directory.dir_fqpn_sha256), None)

    @staticmethod
    def cache_valid_for_sha(sha256: str) -> bool:
        """Check if a directory's scan cache is valid, by SHA256.

        Args:
            sha256: The SHA256 hash of the directory's fully qualified pathname

        Returns:
            True if the directory exists and is not invalidated, False otherwise
        """
        try:
            return DirectoryIndex.objects.filter(dir_fqpn_sha256=sha256, cache_invalidated=False).exists()
        except DatabaseError as e:
            logger.error("Error checking SHA existence in cache: %s", e)
            return False

    def invalidate_cache(self) -> bool:
        """Invalidate this directory's scan cache (single-directory path).

        Same sequence as the former Cache_Storage.remove_from_cache_indexdirs:
        invalidate the thumbnail, flip the invalidation flag, pop the
        directoryindex_cache entry (refreshing this instance so held
        references see the new state), then clear the layout caches.

        Returns:
            True if successfully invalidated, False otherwise
        """
        try:
            self.invalidate_thumb()

            DirectoryIndex.objects.filter(pk=self.pk).update(cache_invalidated=True, cache_lastscan=time.time())

            directoryindex_cache.pop(hashkey(self.dir_fqpn_sha256), None)
            # Refresh so any held reference sees the updated invalidated state
            self.refresh_from_db()

            clear_layout_cache_for_directories({self.pk})

            logger.debug("Removed cache entry for: %s", self.fqpndirectory)
            return True

        except (DatabaseError, AttributeError) as e:
            logger.error("Error removing directory from cache: %s", e)
            return False

    @staticmethod
    def invalidate_cache_by_sha(sha256: str) -> bool:
        """Invalidate a directory's scan cache by SHA256.

        Args:
            sha256: The SHA256 hash of the directory's fully qualified pathname

        Returns:
            True if successfully invalidated, False otherwise
        """
        try:
            found, directory = DirectoryIndex.search_for_directory_by_sha(sha256)

            if not found or directory is None:
                logger.warning("Cannot remove cache for SHA %s - DirectoryIndex not found", sha256)
                return False

            return directory.invalidate_cache()

        except (DatabaseError, AttributeError) as e:
            logger.error("Error removing SHA %s from cache: %s", sha256, e)
            return False

    @staticmethod
    def invalidate_caches(index_dirs: list[DirectoryIndex]) -> bool:
        """Invalidate the scan cache for multiple directories (batch path).

        Extracts the SHA256s and delegates to _invalidate_by_shas, which also
        expands to parent directories and clears the layout and
        directoryindex_cache entries for every affected row.

        Args:
            index_dirs: List of DirectoryIndex instances to invalidate.

        Returns:
            True if any entries were invalidated, False otherwise.
        """
        if not index_dirs:
            return False

        sha_list = [d.dir_fqpn_sha256 for d in index_dirs if d and d.dir_fqpn_sha256]

        if not sha_list:
            return False

        logger.info("Removing %d directories from cache (object-based)", len(sha_list))

        update_count = DirectoryIndex._invalidate_by_shas(sha_list)

        if update_count > 0:
            logger.info("Successfully invalidated %d cache entries (object-based)", update_count)

        return update_count > 0

    @staticmethod
    def _invalidate_by_shas(sha_list: list[str]) -> int:
        """Perform bulk cache invalidation for a list of SHA256 hashes.

        Expands the SHA list to include all parent directories, marks every
        matching row invalidated in one UPDATE, then clears the layout and
        directoryindex_cache entries for all affected directories (including
        parents) — without the pops, cached parent objects would keep
        reporting is_cached=True until LRU eviction and never rescan.

        Args:
            sha_list: List of directory SHA256 hashes to invalidate

        Returns:
            Number of rows marked invalidated
        """
        # Collect all parent directories using efficient batch query approach
        all_dirs_to_invalidate = DirectoryIndex.get_all_parent_shas(sha_list, DIRECTORYINDEX_SR_PARENT)

        with transaction.atomic():
            # Load pk + SHA for every affected row — needed below for the two
            # cache-clear passes. Evaluate ONCE to avoid a double query.
            index_dirs_list = list(DirectoryIndex.objects.filter(dir_fqpn_sha256__in=all_dirs_to_invalidate).only("dir_fqpn_sha256", "id"))

            # Extract SHAs from already-loaded objects (no additional query)
            found_shas = {d.dir_fqpn_sha256 for d in index_dirs_list}

            # One set-based UPDATE — a DirectoryIndex row that exists is by
            # definition trackable, so no missing-entry create pass is needed.
            current_time = time.time()
            update_count = DirectoryIndex.objects.filter(dir_fqpn_sha256__in=found_shas).update(cache_invalidated=True, cache_lastscan=current_time)

        # Clear layout and DirectoryIndex LRU caches for ALL invalidated
        # directories — including parents.
        clear_layout_cache_for_directories({d.pk for d in index_dirs_list})
        _clear_directoryindex_cache(index_dirs_list)

        return update_count

    @staticmethod
    def invalidate_all_caches() -> int:
        """Mark every directory's scan cache invalidated, forcing full rescans.

        Also clears directoryindex_cache wholesale so stale cached instances
        can't keep reporting is_cached=True until LRU eviction. Writes
        cache_lastscan, which mark_scanned_in_bulk() compares.

        Returns:
            Number of records invalidated.
        """
        try:
            updated_count = DirectoryIndex.objects.all().update(cache_invalidated=True, cache_lastscan=time.time())
            logger.info("Invalidated %d cache records", updated_count)
            directoryindex_cache.clear()
            return updated_count
        except DatabaseError as e:
            logger.error("Error clearing all cache records: %s", e)
            return 0

    @staticmethod
    def get_all_parent_shas(sha_list: Sequence[str], select_related: Sequence[str]) -> set[str]:
        """
        Get all parent directory SHAs using optimized batch queries.

        Uses iterative batch fetching rather than a recursive CTE.

        Args:
            sha_list: Sequence of directory SHA256 hashes to find parents for
            select_related: Sequence of related fields to select (required)

        Returns:
            Set containing all input SHAs plus all ancestor SHAs

        Issues O(D) queries, where D is the maximum directory depth.

        Example:
            Input: ["sha_of_/albums/photos/2024", "sha_of_/albums/videos"]
            Output: {"sha_of_/", "sha_of_/albums", "sha_of_/albums/photos",
                     "sha_of_/albums/photos/2024", "sha_of_/albums/videos"}
        """
        if select_related is None:
            raise ValueError("select_related parameter is required")
        if not sha_list:
            return set()

        all_shas = set(sha_list)
        current_level_shas = set(sha_list)
        max_iterations = settings.MAX_DIRECTORY_DEPTH  # Prevent infinite loops (reasonable max directory depth)

        for iteration in range(max_iterations):
            if not current_level_shas:
                break

            # Batch fetch ALL parents for current level in ONE query
            parents = (
                DirectoryIndex.objects.filter(
                    dir_fqpn_sha256__in=current_level_shas,
                    delete_pending=False,
                    parent_directory__isnull=False,
                )
                .select_related(*select_related)
                .values_list("parent_directory__dir_fqpn_sha256", flat=True)
            )

            # Get unique parent SHAs from this level (only new ones).
            # dir_fqpn_sha256 is nullable in the schema; drop any NULLs so the
            # set[str] return contract holds (a NULL parent SHA can't be
            # traversed anyway).
            parent_shas = {sha for sha in parents if sha is not None} - all_shas

            if not parent_shas:
                break  # No more parents to traverse

            all_shas.update(parent_shas)
            current_level_shas = parent_shas  # Next iteration: process these parents

            logger.debug("Parent traversal iteration %d: found %d new parents", iteration + 1, len(parent_shas))

        return all_shas

    @staticmethod
    def delete_directory_record(index_dir: DirectoryIndex, cache_only: bool = False) -> None:
        """
        Delete the Directory_Index record and ensure cache cleanup.

        Accepts a DirectoryIndex record directly, avoiding a lookup.

        FileIndex rows survive as orphans; see `delete_directory()`.

        Args:
            index_dir: DirectoryIndex instance to delete
            cache_only: If True, only clear cache, don't delete the record

        Returns:
            None
        """
        if not index_dir:
            return

        # Use optimized cache removal
        index_dir.invalidate_cache()

        if not cache_only:
            # Delete the directory record (cascades to related records)
            index_dir.delete()
            # The directory's files no longer have a home_directory.
            clear_fileindex_caches()

    @staticmethod
    def delete_directory(fqpn_directory: str, cache_only: bool = False) -> None:
        """
        Delete the Directory_Index data for the fqpn_directory.

        FileIndex records are NOT deleted with the directory: home_directory
        uses on_delete=DB_SET_NULL, so the directory's files survive as orphans
        (home_directory=None). This is intentional — files can be referenced
        from multiple directories, so orphans are a legitimate state. Orphaned
        rows are cleaned up later via the OrphanedFileIndex path in
        ThumbnailFiles.get_or_create_thumbnail_record().

        Args:
            fqpn_directory: text string of fully qualified pathname of the directory
            cache_only: Do not perform a delete on the Directory_Index data

        Returns:
            None
        """
        dir_sha256 = get_dir_sha(normalize_fqpn(fqpn_directory))
        DirectoryIndex.invalidate_cache_by_sha(dir_sha256)
        if not cache_only:
            DirectoryIndex.objects.filter(dir_fqpn_sha256=dir_sha256).delete()
            clear_fileindex_caches()

    def do_files_exist(self, additional_filters: dict[str, Any] | None = None) -> bool:
        """
        Check if any files exist in the current directory with optional filters

        Args:
            additional_filters: Additional Django ORM filters to apply (e.g., filetype, status filters)

        Returns: Boolean indicating if files exist in the directory using QuerySet.exists()
        """
        additional_filters = additional_filters or {}
        return self.FileIndex_entries.filter(delete_pending=False, **additional_filters).exists()

    @cachedmethod(lambda _self: file_counts_cache, key=lambda self: hashkey(self.pk))
    def get_file_counts(self) -> int:
        """
        Return the number of files that are in the database for the current directory

        Results are cached in file_counts_cache keyed on the bare pk (so
        clear_layout_cache_for_directories() can construct the key without a
        stub instance). Invalidated whenever this directory's membership
        changes, via clear_layout_cache_for_directories() — same pattern as
        get_dir_counts().

        Returns: Integer - Number of files in the database for the directory
        """
        return self.FileIndex_entries.filter(delete_pending=False).count()

    @cachedmethod(lambda _self: dir_counts_cache, key=lambda self: hashkey(self.pk))
    def get_dir_counts(self) -> int:
        """
        Return the number of directories that are in the database for the current directory

        Results are cached in dir_counts_cache keyed on the bare pk (so
        clear_layout_cache_for_directories() can construct the key without a
        stub instance). Invalidated whenever this directory's membership
        changes, via clear_layout_cache_for_directories().

        Returns: Integer - Number of directories
        """
        return DirectoryIndex.objects.filter(parent_directory=self.pk, delete_pending=False).count()

    def get_count_breakdown(self) -> dict[str, int]:
        """
        Return the count of items in the directory, broken down by filetype.

        Benchmark-only -- no production callers.

        Returns: dictionary, where the key is the filetype (e.g. "dir", "jpg", "mp4"),
        and the value is the number of items of that filetype.
        A special "all_files" key is used to store the # of all items in the directory (except
        for directories).  (all_files is the sum of all file types, except "dir")
        """
        # TODO: if promoted to production, rewrite as a single
        # `values("filetype__fileext").annotate(Count("id"))` GROUP BY; the
        # per-filetype aggregate emits a FILTER clause for every known
        # filetype whether present in the directory or not.
        filetypes_dict = get_ftype_dict()

        # Single aggregate query for ALL file counts by type
        file_aggregates = self.FileIndex_entries.filter(delete_pending=False).aggregate(
            total_files=Count("id"),
            **{f"type_{ft[1:]}": Count("id", filter=Q(filetype__fileext=ft)) for ft in filetypes_dict},
        )

        # Directory count (separate table, still needs its own query)
        dir_count = DirectoryIndex.objects.filter(parent_directory=self.pk, delete_pending=False).count()

        # Build result dictionary from aggregates
        totals = {ft[1:]: file_aggregates.get(f"type_{ft[1:]}", 0) for ft in filetypes_dict}
        totals["dir"] = dir_count
        totals["all_files"] = file_aggregates["total_files"]

        return totals

    @staticmethod
    def search_for_directory_by_sha(sha_256: str) -> tuple[bool, DirectoryIndex | None]:
        """
        Return the database object matching the dir_fqpn_sha256.

        Results are cached, but a not-found result is never cached — the
        directory may be created moments later (e.g. by add_directory() during
        web discovery), and a cached (False, None) would keep reporting the
        directory as missing until LRU eviction.

        Always loads the full set of relations needed by gallery views
        (DIRECTORYINDEX_SR_FILETYPE_THUMB_PARENT). Cache_watcher and
        management command callers receive a richer object than strictly needed,
        but over-fetching on a cache miss is cheaper than fragmenting the cache
        across multiple select_related variants — which would require iterating
        over all variants to invalidate a single directory.

        Cache key is sha_256 only, so invalidation is a single O(1) pop:
            directoryindex_cache.pop(hashkey(sha_256), None)

        Args:
            sha_256: The SHA-256 hash of the directory's fully qualified pathname

        Returns: A boolean representing the success of the search, and the resultant record
        """
        key = hashkey(sha_256)
        cached_val = directoryindex_cache.get(key)
        if cached_val is not None:
            return cached_val
        try:
            record = DirectoryIndex.objects.select_related(*DIRECTORYINDEX_SR_FILETYPE_THUMB_PARENT).get(
                dir_fqpn_sha256=sha_256,
                delete_pending=False,
            )
        except DirectoryIndex.DoesNotExist:
            return (False, None)  # Not cached — the record may be created shortly after
        result = (True, record)
        directoryindex_cache[key] = result
        return result

    @staticmethod
    def search_for_directory(fqpn_directory: str) -> tuple[bool, DirectoryIndex | None]:
        """
        Return the database object matching the fqpn_directory.
        Returns (False, None) when no matching directory exists.

        NOTE: This method is NOT cached. It delegates to search_for_directory_by_sha()
        which IS cached. Do NOT add @cached decorator here as it creates duplicate cache
        entries (one by path, one by SHA) that become inconsistent during invalidation.

        Always loads DIRECTORYINDEX_SR_FILETYPE_THUMB_PARENT relations via the
        delegate. Callers that previously passed select_related/prefetch_related should
        drop those arguments — the full relation set is always fetched.

        Args:
            fqpn_directory: The fully qualified pathname of the directory

        Returns: A boolean representing the success of the search, and the resultant record
        """
        sha_256 = get_dir_sha(fqpn_directory)
        return DirectoryIndex.search_for_directory_by_sha(sha_256)

    @classmethod
    def find_by_physical_path(cls, physical_path: str) -> DirectoryIndex | None:
        """
        Locate the gallery directory for a physical (drive-level) path.

        Translate an alias/bookmark target on a masters volume to its gallery
        equivalent under the albums root. Resolution order:

        1. Path already under the albums root — direct lookup.
        2. settings.ALIAS_MAPPING override — longest matching prefix, anchored
           at a path-component boundary. A matching prefix is authoritative:
           when the translated directory is missing on disk the target is
           reported as a missing gallery copy rather than falling through to
           suffix matching.
        3. Longest-suffix match against existing gallery DirectoryIndex rows,
           requiring at least two trailing path components. A bare basename
           match is never trusted: across all 474 production aliases,
           every single-component "unique" match linked the WRONG directory
           when the real gallery copy was missing.

        Each candidate is also tried with spaces replaced by underscores (the
        legacy copier renames a directory like "game 1.0" to "game_1.0" in
        the gallery).

        Args:
            physical_path: Resolved alias target (any volume mount path)

        Returns:
            The matching DirectoryIndex record, or None when the target is
            ambiguous, unmapped, or has no gallery copy (details are logged).
        """
        path = normalize_fqpn(physical_path)
        albums_root = cls.get_albums_root()

        if path.startswith(albums_root):
            for candidate in dict.fromkeys((path, path.replace(" ", "_"))):
                found, record = cls.search_for_directory(candidate)
                if found:
                    return record
            logger.warning("Alias target %s is under the albums root but has no DirectoryIndex row", path)
            return None

        # Explicit override table. Longest prefix first so overlapping keys
        # (e.g. ".../masters" and ".../masters/hyp-collective") resolve
        # deterministically. normalize_fqpn() appends a trailing separator,
        # which anchors the startswith() at a path-component boundary —
        # "/volumes/x/videos_old" cannot match a "/volumes/x/videos" key.
        for prefix in sorted(settings.ALIAS_MAPPING, key=len, reverse=True):
            prefix_norm = normalize_fqpn(prefix)
            if not path.startswith(prefix_norm):
                continue
            mapped = normalize_fqpn(os.path.join(settings.ALIAS_MAPPING[prefix], path[len(prefix_norm) :]))
            for candidate in dict.fromkeys((mapped, mapped.replace(" ", "_"))):
                found, record = cls.search_for_directory(candidate)
                if found:
                    return record
                if os.path.isdir(candidate):
                    success, record = cls.add_directory(candidate)
                    if success:
                        return record
            logger.warning(
                "Gallery copy missing: alias target %s maps to %s, which does not exist on disk",
                path,
                mapped,
            )
            return None

        # Suffix matching: the database already knows every gallery directory,
        # so match the target's trailing path components against it, longest
        # suffix first. Stops at two components — never a bare basename.
        components = [part for part in path.split(os.sep) if part]
        for start in range(len(components) - 1):
            suffix = os.sep + os.sep.join(components[start:]) + os.sep
            for candidate in dict.fromkeys((suffix, suffix.replace(" ", "_"))):
                matches = list(
                    cls.objects.filter(
                        fqpndirectory__startswith=albums_root,
                        fqpndirectory__endswith=candidate,
                        delete_pending=False,
                    )[:2]
                )
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    logger.warning(
                        "Ambiguous alias target %s — suffix %s matches multiple gallery directories: %s",
                        path,
                        candidate,
                        ", ".join(match.fqpndirectory for match in matches),
                    )
                    return None
        logger.warning(
            "No gallery match for alias target %s — gallery copy missing or not yet scanned",
            path,
        )
        return None

    @staticmethod
    def return_by_sha256_list(
        sha256_list: list[str],
        sort: int,
        select_related: Sequence[str],
        prefetch_related: Sequence[str],
        user: _AnyUser | None = None,
    ) -> QuerySet[DirectoryIndex]:
        """
        Return directories matching the provided SHA256 list

        Args:
            sha256_list: List of directory SHA256 hashes to filter by
            sort: The sort order of the dirs (0-2)
            select_related: Related fields to select (required)
            prefetch_related: Related fields to prefetch (required)
            user: Requesting user for favorite-first ordering (SORT_MATRIX's
                leading -is_favorited key). None (default) — byte-identical
                to the query before this parameter existed.

        Returns: The sorted query of directories matching the SHA256 list
        """
        if select_related is None:
            raise ValueError("select_related parameter is required")
        if prefetch_related is None:
            raise ValueError("prefetch_related parameter is required")
        # Deferred: avoids a module-load-time cycle — .favorite imports back
        # into this chain via quickbbs.models.
        # pylint: disable-next=import-outside-toplevel
        from .favorite import Favorite

        dirs = DirectoryIndex.objects.filter(dir_fqpn_sha256__in=sha256_list, delete_pending=False)
        if select_related:
            dirs = dirs.select_related(*select_related)
        if prefetch_related:
            dirs = dirs.prefetch_related(*prefetch_related)
        dirs = Favorite.annotate_is_favorited(dirs, user, target_field="directory")
        return dirs.order_by(*SORT_MATRIX[sort])

    def _distinct_file_pks(
        self,
        sort: int,
        additional_filters: dict[str, Any] | None = None,
        user: _AnyUser | None = None,
    ) -> QuerySet:
        """
        Return a values("pk") queryset of this directory's files, deduplicated by file_sha256.

        Step 1 of the two-step distinct design shared by files_in_dir() and
        get_distinct_file_shas(): PostgreSQL DISTINCT ON requires file_sha256
        to lead the ORDER BY, which disrupts the caller's sort order, so the
        caller wraps this queryset as an uncorrelated pk__in subquery and
        applies its own ordering. The deduplicated PK set never leaves the
        database — one round-trip instead of materializing the PKs in Python
        and shipping them back as an IN list.

        Django preserves the DISTINCT ON ordering inside the __in subquery
        because distinct fields are set.

        Args:
            sort: Sort order to apply (0-2)
            additional_filters: Additional Django ORM filters to apply
            user: Requesting user for favorite-first ordering (SORT_MATRIX's
                leading -is_favorited key), or None for the no-favorite path.
                When a file_sha256 has duplicate rows across directories,
                DISTINCT ON's leading (file_sha256, -is_favorited, ...)
                ordering means the favorited instance is preferred as the
                representative row.

        Returns:
            QuerySet selecting one PK per distinct file_sha256, for use as a
            pk__in subquery.
        """
        additional_filters = additional_filters or {}
        # Deferred: avoids a module-load-time cycle — .favorite imports back
        # into this chain via quickbbs.models.
        # pylint: disable-next=import-outside-toplevel
        from .favorite import Favorite

        queryset = self.FileIndex_entries.filter(delete_pending=False, **additional_filters)
        queryset = Favorite.annotate_is_favorited(queryset, user, target_field="file")
        return queryset.order_by("file_sha256", *SORT_MATRIX[sort]).distinct("file_sha256").values("pk")

    @overload
    def files_in_dir(
        self,
        sort: int = ...,
        distinct: Literal[False] = ...,
        additional_filters: dict[str, Any] | None = ...,
        fields_only: list[str] | tuple[str, ...] | None = ...,
        select_related: list[str] | tuple[str, ...] | None = ...,
        user: _AnyUser | None = ...,
    ) -> QuerySet[FileIndex]: ...

    @overload
    def files_in_dir(
        self,
        sort: int = ...,
        *,
        distinct: Literal[True],
        additional_filters: dict[str, Any] | None = ...,
        fields_only: list[str] | tuple[str, ...] | None = ...,
        select_related: list[str] | tuple[str, ...] | None = ...,
        user: _AnyUser | None = ...,
    ) -> list[FileIndex]: ...

    @overload
    def files_in_dir(
        self,
        sort: int = ...,
        distinct: bool = ...,
        additional_filters: dict[str, Any] | None = ...,
        fields_only: list[str] | tuple[str, ...] | None = ...,
        select_related: list[str] | tuple[str, ...] | None = ...,
        user: _AnyUser | None = ...,
    ) -> QuerySet[FileIndex] | list[FileIndex]: ...

    def files_in_dir(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        sort: int = 0,
        distinct: bool = False,
        additional_filters: dict[str, Any] | None = None,
        fields_only: list[str] | tuple[str, ...] | None = None,
        select_related: list[str] | tuple[str, ...] | None = None,
        user: _AnyUser | None = None,
    ) -> QuerySet[FileIndex] | list[FileIndex]:
        """
        Return the files in the current directory

        Args:
            sort: The sort order of the files (0-2)
            distinct: If True, return distinct files based on file_sha256 (deduplicates identical files)
            additional_filters: Additional Django ORM filters to apply (e.g., filetype, status filters)
            fields_only: If provided, return lightweight query with only these fields.
                        With distinct=True: applies to the step-2 re-query, and only
                        when the sort needs no related fields. Current sort modes (0-2)
                        use filetype relations, so step 2 falls back to full rows;
                        step 1 always selects PKs only regardless of this parameter.
            select_related: List of related fields to select (required)
            user: Requesting user for favorite-first ordering (SORT_MATRIX's
                leading -is_favorited key). None (default) — the query is
                byte-identical to before this parameter existed.

        Returns: QuerySet[FileIndex] when distinct=False, list[FileIndex] when distinct=True

        Note:
            When distinct=True, PostgreSQL DISTINCT ON requires file_sha256 to be the first
            ORDER BY field, which disrupts the user's intended sort order. A second database
            query re-sorts the deduplicated results using the user's sort order. This ensures
            consistent collation with the non-distinct path (both use PostgreSQL's collation).

            Previously, re-sorting was done in Python, but Python's default string comparison
            uses Unicode code points (ASCII: '-' 0x2D < '_' 0x5F) while PostgreSQL's
            en_US.UTF-8 collation sorts these differently ('_' < '-'). This caused the
            gallery view (non-distinct, DB sort) and item view navigation (distinct, Python
            sort) to show files in different orders.

            Using fields_only significantly reduces memory usage (~60-70%) when full
            objects with related data aren't needed. Common use cases:
            - Getting file names for filesystem comparison
            - Building file lists with only specific attributes
            - Batch operations needing only IDs or hashes
        """
        if select_related is None:
            raise ValueError("select_related parameter is required")
        if additional_filters is None:
            additional_filters = {}

        files = self.FileIndex_entries.filter(delete_pending=False, **additional_filters)

        # Deferred: avoids a module-load-time cycle — .favorite imports back
        # into this chain via quickbbs.models.
        # pylint: disable-next=import-outside-toplevel
        from .favorite import Favorite

        if distinct:
            # Step 1: Deduplicated-PK subquery (PostgreSQL DISTINCT ON requires
            # file_sha256 as first ORDER BY field, disrupting user's sort order).
            # _distinct_file_pks selects only the PK column — the ORDER BY joins
            # need no select_related/only decoration.
            distinct_pks = self._distinct_file_pks(sort, additional_filters, user=user)

            # Step 2: Wrap the subquery with the user's sort order — a single
            # round-trip; the deduplicated PK set never leaves the database.
            # This avoids Python re-sorting which uses different collation than
            # PostgreSQL (Python ASCII: '-' < '_', PostgreSQL en_US.UTF-8: '_' < '-').
            # DB-side ordering ensures sort order matches the non-distinct
            # path used by the gallery view, preventing navigation mismatches.
            # Import FileIndex here to avoid circular import at module level
            # pylint: disable-next=import-outside-toplevel
            from .fileindex import FileIndex as FileIndexModel

            resorted_qs = FileIndexModel.objects.filter(pk__in=distinct_pks)
            resorted_qs = Favorite.annotate_is_favorited(resorted_qs, user, target_field="file")
            if select_related:
                resorted_qs = resorted_qs.select_related(*select_related)
            if fields_only and not any("__" in f.lstrip("-") for f in SORT_MATRIX[sort]):
                resorted_qs = resorted_qs.only(*fields_only)
            resorted_qs = resorted_qs.order_by(*SORT_MATRIX[sort])

            return list(resorted_qs)

        # Non-distinct: apply the field loading strategy directly
        files = Favorite.annotate_is_favorited(files, user, target_field="file")
        if fields_only:
            files = files.only(*fields_only)
        elif select_related:
            files = files.select_related(*select_related)

        files = files.order_by(*SORT_MATRIX[sort])
        return files

    # Explicit key normalizes keyword and positional calls to hashkey(self, sort, user);
    # cachetools' default key would store get_distinct_file_shas(sort=1) under
    # hashkey(self, sort=1), which clear_layout_cache_for_directories() (which
    # pops the positional hashkey(stub, sort, user_pk)) could never find.
    # user_pk (not the user object) keys the cache: user objects aren't stably
    # hashable/comparable across requests the way a pk int is.
    @cachedmethod(
        lambda _self: distinct_files_cache,
        key=lambda self, sort=0, user=None: hashkey(self, sort, user.pk if user is not None and user.is_authenticated else None),
    )
    def get_distinct_file_shas(self, sort: int = 0, user: _AnyUser | None = None) -> list[str]:
        """
        Get distinct file SHA256s for this directory with caching.

        This method provides memory-efficient caching of distinct file lists for pagination.
        Instead of caching full FileIndex objects (~1KB each), it caches only SHA256 strings
        (~64 bytes each), reducing memory usage by ~94%.

        Cache key: (self, sort, user.pk) - directory instance, sort order,
        and requesting user (None for anonymous/no-user calls, which are
        byte-identical to the pre-favorites query and share one cache entry
        across all anonymous requests).
        Allows efficient pagination across multiple pages without re-fetching distinct files.

        Performance Impact:
        - First call: one query — the deduplicated-PK subquery is evaluated
          inside the outer SHA256 values_list query, so no FileIndex objects,
          joined rows, or PK lists are materialized in Python
        - Subsequent calls: Returns cached list (instant, no DB query)
        - Memory: ~64KB per 1,000 files (just SHA256 strings), multiplied by
          active authenticated-user count now that the key includes user.pk

        Cache Invalidation:
        Automatically cleared by clear_layout_cache_for_directories() when:
        - Directory contents change (cache_watcher)
        - Thumbnails are generated (web views)
        - File properties change (management commands)
        - A favorite affecting this directory is toggled (Favorite.toggle())

        Args:
            sort: Sort order to apply (0-2)
            user: Requesting user for favorite-first ordering (SORT_MATRIX's
                leading -is_favorited key). None (default) — byte-identical
                to the query before this parameter existed.

        Returns:
            List of unique_sha256 strings for distinct files in the directory,
            sorted according to sort order
        """
        # Two-step distinct design (see _distinct_file_pks): the outer query
        # reads only the unique_sha256 column with the user's sort order, with
        # the deduplicated PKs as an inline subquery — one round-trip, no
        # FileIndex objects, joined rows, or PK lists materialized in Python.
        # Import here to avoid circular import at module level
        # pylint: disable-next=import-outside-toplevel
        from .favorite import Favorite

        # pylint: disable-next=import-outside-toplevel
        from .fileindex import FileIndex as FileIndexModel

        distinct_pks = self._distinct_file_pks(sort, user=user)
        queryset = FileIndexModel.objects.filter(pk__in=distinct_pks)
        queryset = Favorite.annotate_is_favorited(queryset, user, target_field="file")
        # cast: unique_sha256 is nullable in the schema (django-stubs types the
        # values_list element as str | None), but scanned files carry a SHA and
        # existing behavior keeps any transient NULL rows in the list rather
        # than silently changing pagination counts.
        return cast(
            "list[str]",
            list(queryset.order_by(*SORT_MATRIX[sort]).values_list("unique_sha256", flat=True)),
        )

    # Same key normalization as get_distinct_file_shas — see the note there.
    @cachedmethod(
        lambda _self: all_files_shas_cache,
        key=lambda self, sort=0, user=None: hashkey(self, sort, user.pk if user is not None and user.is_authenticated else None),
    )
    def get_all_file_shas(self, sort: int = 0, user: _AnyUser | None = None) -> list[str]:
        """
        Get all file SHA256s for this directory (duplicates included) with caching.

        The show_duplicates counterpart of get_distinct_file_shas(): one ordered
        values_list query over unique_sha256, no deduplication step. Item-view
        navigation (build_context_info) and gallery pagination (layout_manager)
        share this list, so prev/next ordering and page boundaries agree even
        for rows with tied sort keys — the DB is consulted once per
        (directory, sort, user) instead of re-deriving positions per request.

        Cache key: (self, sort, user.pk) — directory instance, sort order,
        and requesting user, identical shape to distinct_files_cache, and
        invalidated alongside it by clear_layout_cache_for_directories().

        Args:
            sort: Sort order to apply (0-2)
            user: Requesting user for favorite-first ordering (SORT_MATRIX's
                leading -is_favorited key). None (default) — byte-identical
                to the query before this parameter existed.

        Returns:
            List of unique_sha256 strings for all non-deleted files in the
            directory, sorted according to sort order
        """
        # pylint: disable-next=import-outside-toplevel
        from .favorite import Favorite

        queryset = self.FileIndex_entries.filter(delete_pending=False)
        queryset = Favorite.annotate_is_favorited(queryset, user, target_field="file")
        # cast: same nullable unique_sha256 rationale as get_distinct_file_shas.
        return cast(
            "list[str]",
            list(queryset.order_by(*SORT_MATRIX[sort]).values_list("unique_sha256", flat=True)),
        )

    def get_cover_image(self) -> FileIndex | None:
        """
        Return the cover image for the directory based on priority filename matching.

        PostgreSQL selects the winner in a single query via a priority
        annotation ordered ahead of the default name sort:
            0 — a file already flagged cover_image=True (set by thumbnail_dir
                when a cover is selected)
            1 — a filename matching DIRECTORY_COVER_NAMES (case-insensitive,
                lazy-built query from settings)
            2 — any other file whose type can have a thumbnail
                (filetypes.thumbnail_extensions())

        The flagged=0 tier folds the previous flagged-cover short-circuit
        under the thumbnailable filter; this is safe because cover_image is
        only ever set on files chosen from the thumbnailable set
        (thumbnail_dir).

        Returns:
            FileIndex record if a suitable cover image is found, None otherwise
        """
        # cast: files_in_dir with distinct=False always returns a QuerySet,
        # but its union return type can't be narrowed by mypy.
        files = cast(
            "QuerySet[FileIndex]",
            self.files_in_dir(sort=0, select_related=FILEINDEX_SR_FILETYPE),
        ).filter(filetype__in=filetypes.thumbnail_extensions())

        return (
            files.annotate(
                cover_priority=Case(
                    When(cover_image=True, then=Value(0)),
                    When(get_directory_cover_queries(), then=Value(1)),
                    default=Value(2),
                )
            )
            .order_by("cover_priority", *SORT_MATRIX[0])
            .first()
        )

    def dirs_in_dir(
        self,
        sort: int = 0,
        fields_only: list[str] | tuple[str, ...] | None = None,
        select_related: list[str] | tuple[str, ...] | None = None,
        prefetch_related: list[str] | tuple[str, ...] | None = None,
        user: _AnyUser | None = None,
    ) -> QuerySet[DirectoryIndex]:
        """
        Return the directories in the current directory

        Args:
            sort: The sort order of the directories (0-2)
            fields_only: If provided, return lightweight query with only these fields.
                        Skips expensive select_related/prefetch_related operations.
                        Useful when only paths or IDs are needed for comparison.
            select_related: List of related fields to select (required)
            prefetch_related: List of related fields to prefetch (required)
            user: Requesting user for favorite-first ordering (DIR_SORT_MATRIX's
                leading -is_favorited key). None (default) — the query is
                byte-identical to before this parameter existed.

        Returns: The sorted query of directories

        Note:
            Using fields_only significantly reduces memory usage (~60-70%) when full
            objects with related data aren't needed. Common use cases:
            - Path comparison during filesystem sync
            - Getting directory IDs for batch operations
            - Building simple directory lists
        """
        if select_related is None:
            raise ValueError("select_related parameter is required")
        if prefetch_related is None:
            raise ValueError("prefetch_related parameter is required")
        # Deferred: avoids a module-load-time cycle — .favorite imports back
        # into this chain via quickbbs.models.
        # pylint: disable-next=import-outside-toplevel
        from .favorite import Favorite

        queryset = DirectoryIndex.objects.filter(parent_directory=self.pk, delete_pending=False)
        queryset = Favorite.annotate_is_favorited(queryset, user, target_field="directory")

        if fields_only:
            # Lightweight query - only load specified fields, skip related objects
            return queryset.only(*fields_only).order_by(*DIR_SORT_MATRIX[sort])

        # Full query with all related objects prefetched
        # Files are not prefetched by default: that loads 1-2MB per
        # directory, and counts come from an annotation instead. Prefetch
        # only when the caller asks via prefetch_related.

        # Apply select_related for forward FKs/OneToOne
        if select_related:
            queryset = queryset.select_related(*select_related)

        # Apply prefetch_related for reverse FKs/M2M (on different relationships only)
        if prefetch_related:
            queryset = queryset.prefetch_related(*prefetch_related)

        return queryset.order_by(*DIR_SORT_MATRIX[sort])

    @cachedmethod(lambda _self: get_view_url_cache, key=hashkey)
    def get_view_url(self) -> str:
        """
        Generate the URL for the viewing of the current database item

        Returns
        -------
            Django URL object

        """
        webpath = self.fqpndirectory.removeprefix(self.get_albums_prefix())
        # URL-encode each path component while preserving / separators
        parts = webpath.split("/")
        encoded_parts = [quote(part, safe="") for part in parts]
        webpath = "/".join(encoded_parts)
        return reverse("directories") + webpath

    # pylint: disable-next=unused-argument
    def get_thumbnail_url(self, size=None) -> str:
        """
        Generate the URL for the thumbnail of the current item
        The argument is unused, included for API compt. between FileIndex & DirectoryIndex

        Returns
        -------
            Django URL object

        """
        return reverse(r"thumbnail_dir", args=(self.dir_fqpn_sha256,))

    @staticmethod
    def _make_sibling_link(fqpn: str) -> dict[str, str]:
        """Build a URL/name dict for a sibling directory.

        Mirrors get_view_url(): fqpn is a DB-stored fqpndirectory value,
        always lowercase (normalize_fqpn() invariant), so the prefix to
        strip must come from get_albums_prefix() (also lowercase) rather
        than the raw, possibly mixed-case settings.ALBUMS_PATH — a plain
        str.replace(settings.ALBUMS_PATH, "") silently no-ops whenever
        ALBUMS_PATH itself contains uppercase characters, leaving the full
        absolute filesystem path in the returned url instead of a
        '/albums/...'-relative one.

        Args:
            fqpn: Fully-qualified path of the sibling directory

        Returns:
            Dict with 'url' (percent-encoded, reverse("directories")-prefixed)
            and 'name' (human-readable) keys
        """
        webpath = fqpn.removeprefix(DirectoryIndex.get_albums_prefix()).rstrip("/")
        parts = webpath.split("/")
        encoded_path = "/".join(quote(part, safe="") for part in parts)
        name = unquote(parts[-1]) if parts and parts[-1] else ""
        return {"url": reverse("directories") + encoded_path, "name": name}

    def get_prev_next_siblings(self, sort_order: int = 0) -> tuple[dict | None, dict | None]:
        """
        Get the previous and next sibling directories in parent directory.

        Used for breadcrumb navigation to allow moving between siblings.
        Returns dictionaries with 'url' and 'name' keys for prev/next navigation links.

        This is a sync method — all operations are direct Django ORM calls.
        Wrap with sync_to_async() when calling from async contexts.

        Reads the sibling ordering through get_ordered_sibling_dirs(), which is
        cached in sibling_dirs_cache keyed on (parent_pk, sort) and invalidated
        by clear_layout_cache_for_directories() when the parent's membership
        changes. Steady-state calls are in-memory scans with no queries.

        Args:
            sort_order: Sort order to apply (0=name, 1=date, 2=name only)

        Returns:
            Tuple of (prev_dict, next_dict) where each dict has 'url' and
            'name' keys, or (None, None) if no parent directory
        """
        # No parent directory means this is a root directory.
        # Attname check — comparing self.parent_directory would lazy-load the row.
        if self.parent_directory_id is None:
            return (None, None)

        siblings = get_ordered_sibling_dirs(self.parent_directory_id, sort_order)

        prevdir = None
        nextdir = None

        for count, (dir_sha, _) in enumerate(siblings):
            if dir_sha == self.dir_fqpn_sha256:
                if count >= 1:
                    prevdir = self._make_sibling_link(siblings[count - 1][1])
                if count + 1 < len(siblings):
                    nextdir = self._make_sibling_link(siblings[count + 1][1])
                break

        return (prevdir, nextdir)

    def handle_missing(self) -> None:
        """
        Handle case where this directory doesn't exist on filesystem.

        Called during filesystem synchronization when directory is missing.
        - Deletes this directory record from database
        - Clears cache for parent directory

        This is a sync method — all operations are direct Django ORM calls.
        """
        # Access preloaded parent_directory (loaded via select_related)
        parent_dir = self.parent_directory
        DirectoryIndex.delete_directory_record(self)

        # Clean up parent directory cache if it exists
        if parent_dir:
            DirectoryIndex.delete_directory_record(parent_dir, cache_only=True)

    def process_new_files(self, fs_file_names: dict[str, Path], precomputed_shas: dict[str, tuple] | None = None) -> list[FileIndex]:
        """
        Process new files in this directory that don't exist in the database.

        Creates new FileIndex records for files found on filesystem that don't
        have corresponding database entries.

        Performance Optimization:
        Accepts precomputed SHA256 hashes to enable batch parallel computation.

        Args:
            fs_file_names: Dictionary mapping filenames to Path objects.
            precomputed_shas: Optional dict mapping file paths to
                (file_sha256, unique_sha256) tuples.

        Returns:
            List of unsaved FileIndex instances for the caller to bulk_create.
            Archive files and entries that fail processing are skipped.
        """
        # Deferred: .fileindex imports from .directoryindex at module level (genuine cycle)
        # pylint: disable-next=import-outside-toplevel
        from .fileindex import FileIndex

        records_to_create = []
        if precomputed_shas is None:
            precomputed_shas = {}

        # Single pass through new files
        for _, fs_entry in fs_file_names.items():
            try:
                # Process new file with precomputed SHA if available
                filedata = FileIndex.from_filesystem(fs_entry, directory_id=self, precomputed_sha=precomputed_shas.get(str(fs_entry)))
                if filedata is None:
                    continue

                # Early skip for archives and other excluded types
                filetype = filedata.get("filetype")
                if filetype and filetype.is_archive:
                    continue

                # Create record - home_directory already set via from_filesystem(directory_id=self)
                record = FileIndex(**filedata)
                # record.home_directory = self  # Already set in filedata dict
                records_to_create.append(record)

            except (OSError, ValueError, TypeError) as e:
                logger.error("Error processing new file %s: %s", fs_entry, e)
                continue

        return records_to_create

    @staticmethod
    def save_modification_times(directories: list[DirectoryIndex]) -> None:
        """
        Save changed modification times, and flag the directories for rescanning.

        Also clears each directory's thumbnail, so that a new cover is chosen.

        Args:
            directories: Records whose lastmod has been set to the value on disk.
        """
        logger.info("Directories to update: %d", len(directories))
        with transaction.atomic():
            # Acquire row-level locks before bulk_update to prevent concurrent modifications.
            # The queryset is evaluated (list()) to execute the SELECT FOR UPDATE, but the
            # result is intentionally discarded — only the DB-level locks matter.
            update_ids = [directory.pk for directory in directories]
            list(DirectoryIndex.objects.select_for_update(skip_locked=True).filter(id__in=update_ids).only("id"))
            DirectoryIndex.objects.bulk_update(directories, ["lastmod"], batch_size=settings.DIRECTORY_SYNC_BATCH_SIZE)
            DirectoryIndex.objects.filter(id__in=update_ids).update(thumbnail=None, is_generic_icon=False)
            # Also clears the layout and DirectoryIndex LRU caches, including parents.
            DirectoryIndex.invalidate_caches(directories)

    def sync_subdirectories(self, fs_directories: dict[str, Path]) -> bool:
        """
        Synchronize my subdirectories with filesystem entries.

        Compares database records of subdirectories against filesystem and:
        - Marks missing subdirectories for deletion
        - Updates modification times for changed directories
        - Creates new subdirectories found in filesystem

        This function is SYNC and wrapped with sync_to_async at the call
        site. All DB operations run inside `transaction.atomic()` blocks.


        Thread Safety:
        - All DB operations in transaction.atomic() blocks
        - Safe for WSGI (Gunicorn) and ASGI (Uvicorn/Hypercorn)
        - No thread pool usage = no connection leakage

        Args:
            fs_directories: Dictionary mapping title-cased directory names to
                Path objects (`DiskListing.directories`).

        Returns:
            True if any subdirectory was updated, added, or deleted;
            False if the database already matched the filesystem.
        """
        current_path = normalize_fqpn(self.fqpndirectory)

        # Get all database directories efficiently - use lightweight query for path comparison
        # Avoid loading full objects with select_related/prefetch_related when only paths needed
        # dir_fqpn_sha256 is included so the bulk cache invalidation below can read
        # it from the already-loaded instances without per-record lazy loads.
        all_dirs_queryset = DirectoryIndex.objects.filter(parent_directory=self.pk, delete_pending=False)
        db_dir_entries = list(all_dirs_queryset.only("id", "fqpndirectory", "lastmod", "dir_fqpn_sha256"))
        db_dirs = {entry.fqpndirectory for entry in db_dir_entries}
        # current_path is already normalized (lowercase, resolved, trailing sep).
        # entry.name is lowercased to match DB normalization — normalize_fqpn() lowercases
        # paths, so DB entries are always lowercase. Appending entry.name.lower() + os.sep
        # produces a valid normalized path without needing a normalize_fqpn() syscall per entry.
        fs_dirs = {current_path + entry.name.lower() + os.sep for entry in fs_directories.values()}

        # Check each directory for updates
        updated_records = []
        for db_dir_entry in db_dir_entries:
            if db_dir_entry.fqpndirectory not in fs_dirs:
                continue
            # Extract directory name from full path and title-case it to match fs_directories keys
            # NOTE: fs_directories is keyed by title-cased names (e.g., "Photos"), not full paths
            # (e.g., "/volumes/c-8tb/gallery/albums/photos/"). Using full path would always return None.
            # See return_disk_listing() in file_listings.py which uses normalize_string_title() for keys.
            dir_name = Path(db_dir_entry.fqpndirectory.rstrip(os.sep)).name
            dir_name_titled = normalize_string_title(dir_name)

            if fs_entry := fs_directories.get(dir_name_titled):
                try:
                    fs_stat = fs_entry.stat()
                    # Update modification time if changed (DirectoryIndex doesn't track size)
                    if db_dir_entry.lastmod != fs_stat.st_mtime:
                        db_dir_entry.lastmod = fs_stat.st_mtime
                        updated_records.append(db_dir_entry)
                except OSError as e:
                    logger.error("Error checking directory %s: %s", db_dir_entry.fqpndirectory, e)

        if updated_records:
            DirectoryIndex.save_modification_times(updated_records)

        # Create new directories BEFORE deleting old ones to prevent foreign key violations
        new_dirs = fs_dirs - db_dirs
        if new_dirs:
            logger.info("Directories to add: %d", len(new_dirs))
            with transaction.atomic():
                DirectoryIndex.add_subdirectories(current_path, new_dirs)
            # Clear cache for parent directory (self) to show new subdirectories in web view
            self.invalidate_cache()

        # Delete directories that no longer exist in filesystem
        deleted_dirs = db_dirs - fs_dirs
        if deleted_dirs:
            logger.info("Directories to delete: %d", len(deleted_dirs))
            with transaction.atomic():
                all_dirs_queryset.filter(fqpndirectory__in=deleted_dirs).delete()
                clear_fileindex_caches()
                self.invalidate_cache()

        return bool(updated_records or new_dirs or deleted_dirs)

    @staticmethod
    def _file_needs_check(row: Any, fs_stat: os.stat_result) -> bool:
        """
        Return True if a lightweight DB row may need a full check_for_updates() pass.

        Mirrors every unconditional update trigger in FileIndex.check_for_updates()
        so files that are already correct on disk can be skipped without ever
        instantiating a full ORM object. Deliberately over-inclusive for link
        files (see comment below) since the precise repair decision still lives
        in check_for_updates()/virtual_directory_needs_repair().

        Args:
            row: One dict from a FileIndex.objects.values(...) query, containing
                at least "lastmod", "size", "file_sha256", "duration",
                "is_animated", "filetype__fileext", "filetype__is_movie",
                "filetype__is_link".
            fs_stat: stat() result for the matching filesystem entry.

        Returns:
            True if this row should be routed into the full ORM fetch (Stage 2).
        """
        # filetype__is_link is over-inclusive on purpose: virtual_directory_needs_repair()
        # needs a live instance to check, so every link/alias file is routed to
        # Stage 2 rather than evaluating that condition here.
        return (
            row["lastmod"] != fs_stat.st_mtime
            or row["size"] != fs_stat.st_size
            or row["file_sha256"] is None
            or row["filetype__is_link"]
            or (row["filetype__is_movie"] and row["duration"] is None)
            or (row["filetype__fileext"] == ".gif" and not row["is_animated"])
        )

    @staticmethod
    def _find_changed_ids(
        candidate_rows: list[Any],
        matching_lower_names: set[str] | Any,
        fs_names_lower_map: dict[str, str],
        fs_file_names_dict: dict[str, Any],
    ) -> list[int]:
        """
        Return ids of matched FileIndex rows that Stage 1 flags as possibly changed.

        Args:
            candidate_rows: Dict rows from FileIndex.objects.values(...), one
                per non-deleted file in this directory.
            matching_lower_names: Lowercased filenames present in both DB and
                filesystem.
            fs_names_lower_map: Maps lowercased filesystem name -> original
                cased filesystem name.
            fs_file_names_dict: Maps original cased filesystem name -> Path.

        Returns:
            List of FileIndex ids that should be routed into the Stage 2 fetch.
        """
        changed_ids = []
        for row in candidate_rows:
            name_lower = row["name"].lower()
            if name_lower not in matching_lower_names:
                continue
            fs_name = fs_names_lower_map[name_lower]
            fs_entry = fs_file_names_dict[fs_name]
            if DirectoryIndex._file_needs_check(row, fs_entry.stat()):
                changed_ids.append(row["id"])
        return changed_ids

    def sync_files(self, fs_files: dict[str, Path], bulk_size: int) -> bool:
        """
        Synchronize my files with filesystem entries.

        Compares database FileIndex records against filesystem and:
        - Marks missing files as delete_pending
        - Updates modified files (size, timestamps, SHA256)
        - Creates new files found in filesystem
        - Uses bulk operations for efficiency

        Two-Stage Update Detection:
        Stage 1 fetches a lightweight dict per matched file (via .values()) and
        runs _file_needs_check() against the filesystem stat — no ORM object
        instantiation, no JOIN materialization. Stage 2 (the existing
        check_for_updates() pass) only loads full FileIndex objects for files
        Stage 1 flagged as possibly changed. Files whose size/mtime/hash/
        duration/is_animated already match are skipped entirely. See
        _file_needs_check() for the exact conditions mirrored from
        check_for_updates().

        This is a SYNC function, wrapped with sync_to_async at the call
        site; transactions are handled in `FileIndex.bulk_sync()`.

        Args:
            fs_files: Dictionary mapping title-cased filenames to Path
                objects (`DiskListing.files`). Holds no directories.
            bulk_size: Size of batches for bulk operations (updates/creates).

        Returns:
            True if any file was updated, created, or deleted; False if the
            database already matched the filesystem.
        """
        # Inline import to avoid circular dependency: .fileindex → .models → .directoryindex
        # pylint: disable-next=import-outside-toplevel
        from .fileindex import FileIndex

        fs_file_names = list(fs_files)

        # Build case-insensitive lookup dictionary for matching
        # Maps lowercase filename -> original cased filename from filesystem
        fs_names_lower_map = {name.lower(): name for name in fs_file_names}

        # Stage 1: lightweight dict-row fetch (no ORM instantiation, no JOIN
        # materialization) carrying just enough fields to decide whether each
        # matched file might need a full check_for_updates() pass.
        candidate_rows = list(
            FileIndex.objects.filter(home_directory=self.pk, delete_pending=False).values(
                "id",
                "name",
                "lastmod",
                "size",
                "file_sha256",
                "duration",
                "is_animated",
                "filetype__fileext",
                "filetype__is_movie",
                "filetype__is_link",
            )
        )

        # Find files that exist in both DB and filesystem (case-insensitive match)
        # Build lowercase map from database names for matching
        db_names_lower_set = {row["name"].lower() for row in candidate_rows}
        # dict.keys() is a set-like view (keys are inherently unique) — supports & directly
        matching_lower_names = fs_names_lower_map.keys() & db_names_lower_set

        # Stage 1 delta filter: only rows that are both matched by filesystem
        # name and flagged by _file_needs_check() go on to Stage 2.
        changed_ids = self._find_changed_ids(candidate_rows, matching_lower_names, fs_names_lower_map, fs_files)

        # Stage 2: load full objects with select_related only for files that
        # Stage 1 flagged as possibly needing an update.
        # cast: files_in_dir with distinct=False always returns a QuerySet,
        # but its union return type can't be narrowed by mypy.
        potential_updates = (
            list(
                cast(
                    "QuerySet[FileIndex]",
                    self.files_in_dir(select_related=FILEINDEX_SR_FILETYPE_VIRTUAL),
                ).filter(id__in=changed_ids)
            )
            if changed_ids
            else []
        )

        # Pair each record with its file on disk (case-insensitive name match).
        # The stat is taken before hashing: a file written to while it is hashed
        # then differs from the stored lastmod, and the next rescan hashes it again.
        checks: list[tuple[FileIndex, Path, os.stat_result]] = []
        paths_to_hash: list[str] = []
        for db_file_entry in potential_updates:
            fs_entry = fs_files[fs_names_lower_map[db_file_entry.name.lower()]]
            try:
                fs_stat = fs_entry.stat()
            except OSError as e:
                logger.error("Error checking file %s: %s", fs_entry, e)
                continue
            checks.append((db_file_entry, fs_entry, fs_stat))
            if not db_file_entry.file_sha256 or db_file_entry.lastmod != fs_stat.st_mtime or db_file_entry.size != fs_stat.st_size:
                paths_to_hash.append(str(fs_entry))

        # Parallel SHA256 computation for new content and missing hashes
        sha_results = _batch_compute_file_shas(paths_to_hash)

        # Single pass through files needing updates
        records_to_update = []
        for db_file_entry, fs_entry, fs_stat in checks:
            updated_record = db_file_entry.check_for_updates(
                fs_entry=fs_entry,
                home_directory=self,
                fs_stat=fs_stat,
                precomputed_sha=sha_results.get(str(fs_entry)),
            )
            if updated_record:
                records_to_update.append(updated_record)

        # Files in the database but not on disk. Names are compared in lowercase:
        # the listing title-cases names ("Myfile.Txt"), the database may not.
        files_to_delete_ids = [row["id"] for row in candidate_rows if row["name"].lower() not in fs_names_lower_map]

        # Process new files - case-insensitive: fs files NOT matching any db file
        # Filesystem files whose lowercase name is NOT in database (case-insensitive)
        fs_file_names_for_creation = [name for name in fs_file_names if name.lower() not in db_names_lower_set]
        creation_fs_files = {name: fs_files[name] for name in fs_file_names_for_creation}

        # Batch compute SHA256 for new files (excluding links/archives which are handled individually)
        new_file_paths = []
        for fs_entry in creation_fs_files.values():
            fileext = fs_entry.suffix.lower() if fs_entry.suffix else ""
            # Only batch non-link files (links are hashed individually
            # in FileIndex.from_filesystem).
            if fileext and fileext != "." and fileext not in (".link", ".alias"):
                new_file_paths.append(str(fs_entry))

        # Parallel SHA256 computation for new files
        new_sha_results = {}
        if new_file_paths:
            new_sha_results = _batch_compute_file_shas(new_file_paths)

        records_to_create = self.process_new_files(creation_fs_files, new_sha_results)

        # Execute batch operations with transactions
        FileIndex.bulk_sync(records_to_update, records_to_create, files_to_delete_ids, bulk_size)

        return bool(records_to_update or records_to_create or files_to_delete_ids)


@receiver(setting_changed)
def _forget_albums_paths_on_change(*, setting: str, **_kwargs: Any) -> None:
    """Drop DirectoryIndex's cached albums paths when ALBUMS_PATH changes (override_settings)."""
    if setting == "ALBUMS_PATH":
        DirectoryIndex.forget_albums_paths()


# The lambda is required (not key=hashkey): it rebinds keyword-argument calls
# to positional hashing so hashkey(pk, sort) always matches the keys popped by
# clear_layout_cache_for_directories().
@cached(sibling_dirs_cache, key=lambda parent_pk, sort: hashkey(parent_pk, sort))  # pylint: disable=unnecessary-lambda
def get_ordered_sibling_dirs(parent_pk: int, sort: int) -> list[tuple[str, str]]:
    """
    Return the ordered list of subdirectories of a parent directory.

    Shared, cached source for sibling-directory ordering: consumed by
    DirectoryIndex.get_prev_next_siblings() (prev/next navigation links) and
    frontend.managers.layout_manager() (page_locale computation), replacing
    the per-request sibling fetch each of those previously performed.

    Results are cached in sibling_dirs_cache keyed hashkey(parent_pk, sort)
    (explicit key function so keyword-argument calls hash identically).
    Invalidated by clear_layout_cache_for_directories() — the parent directory
    is in the invalidated set whenever a subdirectory is added, removed, or
    renamed.

    Args:
        parent_pk: Primary key of the parent DirectoryIndex row
        sort: Sort order to apply (0=name, 1=date, 2=name only)

    Returns:
        Ordered list of (dir_fqpn_sha256, fqpndirectory) tuples for the
        parent's subdirectories, excluding delete-pending rows.

    Note:
        Sibling navigation order is NOT favorite-aware; favorite-first
        ordering applies to gallery listings only. DIR_SORT_MATRIX's
        leading -is_favorited key still needs an is_favorited annotation
        on any queryset it orders, so this always annotates the
        `Value(False, ...)` no-op constant, NEVER a user-correlated
        Exists.
    """
    # Deferred: avoids a module-load-time cycle — .favorite imports back
    # into this chain via quickbbs.models.
    # pylint: disable-next=import-outside-toplevel
    from .favorite import Favorite

    queryset = DirectoryIndex.objects.filter(parent_directory=parent_pk, delete_pending=False)
    queryset = Favorite.annotate_is_favorited(queryset, None, target_field="directory")
    # cast: dir_fqpn_sha256 is nullable in the schema (django-stubs types the
    # tuple element as str | None), but add_directory() always computes it, so
    # every stored row carries a SHA.
    return cast(
        "list[tuple[str, str]]",
        list(queryset.order_by(*DIR_SORT_MATRIX[sort]).values_list("dir_fqpn_sha256", "fqpndirectory")),
    )


def _reload_directory(directory_record: DirectoryIndex) -> bool:
    """Reload the record from the database and return True, or return False if it has been deleted."""
    try:
        directory_record.refresh_from_db()
    except DirectoryIndex.DoesNotExist:
        logger.info(
            "Directory record deleted before sync (cascade from parent): %s",
            directory_record.fqpndirectory,
        )
        return False
    return True


def update_database_from_disk(directory_record: DirectoryIndex, unchanged: list[DirectoryIndex] | None = None) -> DirectoryIndex | None:
    """
    Update database entries to match filesystem state for a given directory.

    This is a sync function — all operations are direct Django ORM calls.
    Wrap with sync_to_async() when calling from async contexts.

    Args:
        directory_record: DirectoryIndex record for the directory to synchronize.
        unchanged: For a caller that has just loaded a batch of records. The
            record is not reloaded, and a directory that already matches the
            disk is appended here instead of being marked scanned; the caller
            passes the list to DirectoryIndex.mark_scanned_in_bulk().

    Returns:
        The directory_record on success, None on early exit (already cached,
        deleted concurrently, or missing from the filesystem).

    Example:
        >>> success, directory = DirectoryIndex.search_for_directory_by_sha(sha)
        >>> if success and not directory.is_cached:
        ...     update_database_from_disk(directory)
    """
    dirpath = directory_record.fqpndirectory

    # Never sync a record that lies outside the albums root: legacy
    # out-of-tree rows (pre-2026-07 alias system) would otherwise spawn
    # more out-of-tree DirectoryIndex/FileIndex rows for their on-disk
    # children via sync_subdirectories/sync_files.
    if not DirectoryIndex.is_in_albums_tree(dirpath):
        logger.warning("Refusing to sync out-of-tree directory record (pk=%s): %s", directory_record.pk, dirpath)
        return None

    logger.debug("Starting sync of directory: %s", dirpath)
    start_time = time.perf_counter()
    # Use simplified batch sizing
    bulk_size = settings.BATCH_SIZES.get("db_write", 100)

    # Fast path: if the directory was already valid when loaded by _find_directory,
    # skip the extra DB round-trip. The object is fresh enough for this request.
    if directory_record.is_cached:
        logger.debug("Directory %s is already cached, skipping sync.", dirpath)
        return None

    # Reload from DB before doing work: the watchdog may have flipped
    # cache_invalidated between when this object was loaded and now.
    if unchanged is None and not _reload_directory(directory_record):
        return None

    # Re-check after reload in case the watchdog re-validated it concurrently.
    if directory_record.is_cached:
        logger.debug("Directory %s was re-cached during reload, skipping sync.", dirpath)
        return None

    logger.debug("Rescanning directory: %s", dirpath)

    # Timed separately from start_time above: start_time also covers the
    # is_cached/refresh_from_db short-circuits, which are near-zero-cost and
    # would dilute a measurement of actual scan duration. rescan_start marks
    # entry into the real filesystem-scan branch, whose duration is
    # unbounded and proportional to directory size.
    rescan_start = time.perf_counter()

    # Get filesystem entries using the directory path from the record
    success, listing = return_disk_listing_sync(dirpath)
    if not success:
        # A batched record is not reloaded above, and an earlier directory in
        # the batch may have deleted it.
        if unchanged is None or _reload_directory(directory_record):
            logger.warning("File path doesn't exist, removing from cache and database: %s", dirpath)
            directory_record.handle_missing()
        return None

    # Direct sync calls — no boundary crossings needed.
    # Evaluate both (avoid short-circuit) so files still sync when
    # subdirectories already changed.
    dirs_changed = directory_record.sync_subdirectories(listing.directories)
    files_changed = directory_record.sync_files(listing.files, bulk_size)

    # A newly-appeared .inkj file gets its FileIndex row from sync_files()
    # above, same as any other file type, but still needs turning into a
    # playable Story — the live-web counterpart to `manage.py scan
    # --add_files`'s ingest_stories() pass, scoped to just this directory.
    # Only worth the query when something on disk actually changed.
    # Inline import: quickbbs -> interactive_fiction would otherwise be a
    # reverse dependency (interactive_fiction already imports quickbbs.models).
    if files_changed:
        # pylint: disable-next=import-outside-toplevel
        from interactive_fiction.ingestion import ingest_stories_in_directory

        ingest_stories_in_directory(directory_record)

    # Cache the result using the directory record
    if unchanged is None or dirs_changed or files_changed:
        directory_record.mark_scanned()
    else:
        unchanged.append(directory_record)
    rescan_elapsed = time.perf_counter() - rescan_start
    # Only log when a change was actually applied — an unchanged rescan is noise.
    if dirs_changed or files_changed:
        logger.info("Cached directory: %s", dirpath)
    # INFO-level and production-visible (unlike the total-duration DEBUG log
    # below, which includes the short-circuit checks): this is the actual
    # scan cost, proportional to directory size and file count, with no
    # current upper bound. Kept as a plain log line rather than a metrics
    # counter since no metrics backend is wired up in this codebase yet.
    logger.info("Directory rescan took %.4fs: %s (%d files)", rescan_elapsed, dirpath, len(listing.files))
    logger.debug("Elapsed time (sync database from disk): %.4fs", time.perf_counter() - start_time)

    # Close connections that have exceeded CONN_MAX_AGE (may have gone stale during sync)
    close_old_connections()
    return directory_record
