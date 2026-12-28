"""The single ingestion process for Interactive Fiction — a dedicated
command for the Albums/interactive_fiction/ subtree, parallel to (never
part of) the general-purpose `scan` command that walks the whole gallery.

Everything an IF game needs to go from files on disk to a playable story
happens here, in one pass, in this order:

1. **Verify and ingest stories** — tombstone stories whose source file is
   gone, refresh those whose content changed, create/refresh one Story per
   game bundle from its manifest.
2. **Sync EngineAPI rows** for the generic `engine_plugins/` and each
   game's own API modules (new ones start disabled, per that function's
   safe-by-default posture).

A game enters the database as a bundle. A bundle is one file, read in
place, and it resolves its own media tags from itself at request time, so
nothing here walks a subtree or hashes per-file rows. The stage that did —
running `add_directories`/`add_files` — existed for folder games and is
commented out in `handle()` alongside the folder ingestion itself.

This used to be a standalone script, run by hand.

Usage:
    python manage.py scan_if_stories
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from interactive_fiction.ingestion import (  # game_folders,
    ingest_stories,
    verify_stories,
)
from interactive_fiction.models import Story, sync_engine_apis
from quickbbs.directoryindex import DirectoryIndex

# Unused while folder ingestion is disabled; restore with it.
# from quickbbs.management.commands.add_directories import add_directories
# from quickbbs.management.commands.add_files import add_files


class Command(BaseCommand):
    """Scan Albums/interactive_fiction/ only, ingest Story rows, sync EngineAPI."""

    help = "Scan Albums/interactive_fiction/ (recursively, never the rest of the gallery), ingest/refresh Story rows, and sync EngineAPI."

    def add_arguments(self, parser):
        """Register this command's one shared option.

        Args:
            parser: The argparse parser supplied by Django.
        """
        parser.add_argument(
            "--max_count",
            type=int,
            default=0,
            help="Accepted for compatibility; nothing is walked per-file now that only bundles are ingested.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Ingest/verify Story rows from game bundles, sync EngineAPI.

        Args:
            *args: Unused positional arguments from Django.
            **options: Parsed command-line options.

        Raises:
            CommandError: If Albums/interactive_fiction/ doesn't exist
                yet under the configured albums root.
        """
        start_path = f"{DirectoryIndex.get_albums_root()}/interactive_fiction"
        if not DirectoryIndex.is_in_albums_tree(start_path):
            raise CommandError(f"'{start_path}' is not within the configured albums root ({DirectoryIndex.get_albums_root()}).")

        # A bundle has no per-file rows to hash, walk or relink: it is one
        # file, read in place. These two stages existed for folder
        # games, which are no longer ingested, so nothing needs the walk.
        # Restoring folder ingestion means restoring this block.
        # folder_games = bool(game_folders())
        # if folder_games:
        #     add_directories(max_count=max_count, start_path=start_path)
        #     add_files(max_count=max_count, start_path=start_path)

        tombstoned, restored, refreshed = verify_stories()
        if tombstoned or restored or refreshed:
            self.stdout.write(f"Interactive Fiction: {tombstoned} tombstoned, {restored} restored, {refreshed} refreshed")

        ingested = ingest_stories()
        if ingested:
            self.stdout.write(self.style.SUCCESS(f"Interactive Fiction: {ingested} game(s) ingested/refreshed"))

        # Every bundle is re-examined on each scan (ingest_stories), so a
        # game disabled for failing its integrity check is reported here
        # rather than only in the log.
        refused = Story.objects.exclude(game_ingestion_error="").filter(is_available=False).count()
        if refused:
            self.stdout.write(self.style.ERROR(f"Interactive Fiction: {refused} game(s) unavailable — see game_ingestion_error in admin"))

        created_count, updated_count = sync_engine_apis()
        self.stdout.write(
            self.style.SUCCESS(f"Engine APIs synced: {created_count} newly discovered (disabled by default), {updated_count} already known.")
        )
