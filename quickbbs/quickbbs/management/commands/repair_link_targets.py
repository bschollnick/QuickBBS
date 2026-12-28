"""
Django management command to re-resolve link file targets.

First force-syncs every directory containing link files from disk so the
report reflects the filesystem at the time it runs — never stale FileIndex
rows (e.g. a link renamed on disk but not yet rescanned). Then re-runs
alias/link resolution for every link file in the index and repoints any
whose stored virtual_directory no longer matches the current resolution
(e.g. rows created before a masters volume's translation existed). Also
reports link files whose targets cannot be resolved and DirectoryIndex rows
outside the albums tree.

The directory sync runs even with --dry-run: it is the same sync browsing a
directory triggers, and without it the report would describe the database's
last scan rather than the disk. --dry-run only skips repointing.

Usage:
    python manage.py repair_link_targets --dry-run
    python manage.py repair_link_targets
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from quickbbs.directoryindex import DirectoryIndex, update_database_from_disk
from quickbbs.fileindex import FileIndex
from quickbbs.management.commands.management_helper import repair_links


class Command(BaseCommand):
    """Re-resolve every link file's virtual_directory against current rules."""

    help = "Re-resolve alias/link virtual_directory targets and report broken links"

    def add_arguments(self, parser) -> None:
        """Register the --dry-run option.

        Args:
            parser: The argparse parser supplied by Django.
        """
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without saving anything.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Re-resolve all link targets, report results, and list out-of-tree directories.

        Clears the alias resolution cache first so stale resolutions from
        before a mapping change are recomputed, then force-syncs every
        directory containing link files so the report reflects the disk at
        run time. With --dry-run, repoints are reported but not saved (the
        directory sync still runs — see module docstring).

        Args:
            *args: Unused positional arguments from Django.
            **options: Parsed command-line options.
        """
        dry_run: bool = options["dry_run"]
        prefix = "[dry-run] " if dry_run else ""

        # Stale resolutions may be cached from before a mapping/algorithm change
        FileIndex._alias_cache.clear()  # pylint: disable=protected-access

        # A rescan logs one INFO line per directory, whether or not anything changed.
        sync_logger = logging.getLogger("quickbbs.directoryindex")
        previous_level = sync_logger.level
        sync_logger.setLevel(logging.WARNING)
        try:
            synced = self._sync_link_directories()
        finally:
            sync_logger.setLevel(previous_level)
        self.stdout.write(f"Synced {synced} link-holding directories from disk")

        result = repair_links(dry_run=dry_run)
        for link_path, old_target, new_target in result.repointed:
            self.stdout.write(f"{prefix}repoint {link_path}\n    {old_target}\n    → {new_target}")

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(f"{prefix}Checked: {result.checked}   Repointed: {len(result.repointed)}"))
        for heading, paths in (
            ("Link files in DB but missing on disk", result.missing_files),
            ("Links that no longer resolve but whose gallery directory exists (left as they are)", result.kept),
            ("Broken links (see log for reasons)", result.broken),
        ):
            if paths:
                self.stdout.write(self.style.WARNING(f"\n{heading}: {len(paths)}"))
                for path in paths:
                    self.stdout.write(f"    {path}")

        self._report_out_of_tree_directories()

    def _sync_link_directories(self) -> int:
        """
        Force-sync every directory containing link files from disk.

        Invalidates the scan cache for each distinct home directory of a
        live link row (via the batch invalidation path, which also clears
        the layout and DirectoryIndex LRU caches), then rescans each with
        update_database_from_disk(). This removes FileIndex rows for links
        deleted or renamed on disk and indexes new ones, so the link checks
        that follow operate on the filesystem's current state rather than
        the last scan.

        Returns:
            Number of directories synced.
        """
        dir_ids = list(
            FileIndex.objects.filter(filetype__is_link=True, delete_pending=False)
            .exclude(home_directory=None)
            .values_list("home_directory_id", flat=True)
            .distinct()
        )
        if not dir_ids:
            return 0

        directories = list(DirectoryIndex.objects.filter(pk__in=dir_ids, delete_pending=False))
        # A valid cache flag makes update_database_from_disk() skip the
        # rescan, so invalidate first — the report must reflect the disk
        # now, not whenever each directory was last scanned.
        DirectoryIndex.invalidate_caches(directories)

        synced = 0
        # Re-fetch: invalidate_caches() flipped cache_invalidated via a bulk
        # UPDATE, and update_database_from_disk() consults the in-memory
        # flag before doing any work. Materialized (not .iterator()) because
        # update_database_from_disk() calls close_old_connections(), which
        # would kill a streaming cursor mid-loop.
        for directory in list(DirectoryIndex.objects.filter(pk__in=dir_ids, delete_pending=False)):
            update_database_from_disk(directory)
            synced += 1
        return synced

    def _report_out_of_tree_directories(self) -> None:
        """Report DirectoryIndex rows outside the albums tree (never deletes)."""
        albums_root = DirectoryIndex.get_albums_root()
        out_of_tree = (
            DirectoryIndex.objects.exclude(fqpndirectory__startswith=albums_root)
            .filter(delete_pending=False)
            .annotate(
                link_refs=Count(
                    "Virtual_FileIndex",
                    filter=Q(Virtual_FileIndex__delete_pending=False),
                    distinct=True,
                ),
                file_refs=Count(
                    "FileIndex_entries",
                    filter=Q(FileIndex_entries__delete_pending=False),
                    distinct=True,
                ),
            )
            .order_by("fqpndirectory")
        )
        rows = list(out_of_tree.values_list("id", "fqpndirectory", "link_refs", "file_refs"))
        if not rows:
            return
        self.stdout.write(self.style.WARNING(f"\nDirectoryIndex rows outside the albums tree: {len(rows)}"))
        self.stdout.write("Stale rows from pre-fix alias resolution — review and remove manually (0 refs = safe):")
        for pk, fqpn, link_refs, file_refs in rows:
            self.stdout.write(f"    id={pk}  links→{link_refs}  files-in-dir→{file_refs}  {fqpn}")
