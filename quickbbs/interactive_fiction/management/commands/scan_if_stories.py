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

A game enters the database as a bundle: one file, read in place, so
nothing here walks a subtree or hashes per-file rows.

Usage:
    python manage.py scan_if_stories
"""

from __future__ import annotations

import os
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from interactive_fiction.ingestion import ingest_stories, verify_stories
from interactive_fiction.models import Story, sync_engine_apis
from quickbbs.directoryindex import DirectoryIndex


class Command(BaseCommand):
    """Scan Albums/interactive_fiction/ only, ingest Story rows, sync EngineAPI."""

    help = "Scan Albums/interactive_fiction/ (recursively, never the rest of the gallery), ingest/refresh Story rows, and sync EngineAPI."

    def handle(self, *args: Any, **options: Any) -> None:
        """Ingest/verify Story rows from game bundles, sync EngineAPI.

        Args:
            *args: Unused positional arguments from Django.
            **options: Unused; the command has no options of its own.

        Raises:
            CommandError: If Albums/interactive_fiction/ doesn't exist
                yet under the configured albums root.
        """
        start_path = os.path.join(DirectoryIndex.get_albums_root(), "interactive_fiction")
        if not DirectoryIndex.is_in_albums_tree(start_path):
            raise CommandError(f"'{start_path}' is not within the configured albums root ({DirectoryIndex.get_albums_root()}).")

        tombstoned, restored, refreshed = verify_stories()
        if tombstoned or restored or refreshed:
            self.stdout.write(f"Interactive Fiction: {tombstoned} tombstoned, {restored} restored, {refreshed} refreshed")

        ingested = ingest_stories()
        if ingested:
            self.stdout.write(self.style.SUCCESS(f"Interactive Fiction: {ingested} game(s) up to date"))

        # Every bundle is re-examined on each scan (ingest_stories), so a
        # game disabled for failing its integrity check is reported here
        # rather than only in the log.
        refused = Story.objects.exclude(game_ingestion_error="").filter(is_available=False).count()
        if refused:
            self.stdout.write(self.style.ERROR(f"Interactive Fiction: {refused} game(s) unavailable — see game_ingestion_error in admin"))

        unapproved = Story.objects.filter(is_available=True, is_engine_trusted=False).exclude(game_required_plugins=[]).count()
        if unapproved:
            self.stdout.write(
                self.style.WARNING(f"Interactive Fiction: {unapproved} game(s) need approval to run their plugins — see is_engine_trusted in admin")
            )

        created_count, updated_count = sync_engine_apis()
        self.stdout.write(
            self.style.SUCCESS(f"Engine APIs synced: {created_count} newly discovered (disabled by default), {updated_count} already known.")
        )
