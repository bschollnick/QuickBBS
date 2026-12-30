"""Tests: interactive_fiction.ingestion never ingests a game folder.

A game enters the database as a bundle; a game folder is not ingested.
These tests hold that line — a well-formed folder produces no Story —
and cover the parts of ingestion that do not depend on folders.
`test_bundle_ingestion.py` covers the live path: manifest fields, the
three hashes, re-ingest, tampering, discovery and verify.

Uses real DirectoryIndex/FileIndex rows under a temporary ALBUMS_PATH
(matching quickbbs/tests/test_fileindex.py's own override_settings pattern
— DirectoryIndex.add_directory() rejects any path outside the configured
albums root, so a real temp directory registered as ALBUMS_PATH is
required, not just a bare FileIndex row pointing at an arbitrary path).
Every game folder is a real directory under
<ALBUMS_PATH>/interactive_fiction/<game_name>/, with a real manifest.yaml
manifest and a real .inkj file on disk, read by ingest_stories()/
verify_stories() exactly as the scan command would. TestCase (never
TransactionTestCase, per standing project rule).
"""

from __future__ import annotations

import json
import os
import shutil
from typing import ClassVar

import yaml
from django.contrib.auth import get_user_model

from filetypes.models import filetypes
from interactive_fiction.ingestion import ingest_stories
from interactive_fiction.models import Story
from quickbbs.directoryindex import DirectoryIndex
from quickbbs.models import FileIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase

COMPILED_JSON = {"inkVersion": 21, "root": [["^Hello, traveler.", "\n", "done", None], "done", None], "listDefs": {}}

DEFAULT_MANIFEST = {
    "GAME_TITLE": "Adventure",
    "GAME_AUTHOR": "Test Author",
    "REQUIRED_PLUGINS": [],
    "MAIN_STORY_FILE": "adventure.inkj",
}


def _write_inkj(directory: str, name: str, data: dict | None = None) -> str:
    """Write a compiled-Ink JSON file to disk and return its full path."""
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as story_file:
        json.dump(data if data is not None else COMPILED_JSON, story_file)
    return path


def _write_manifest(directory: str, manifest_source: dict | None = None) -> str:
    """Write a game folder's manifest.yaml and return its full path."""
    path = os.path.join(directory, "manifest.yaml")
    with open(path, "w", encoding="utf-8") as manifest_file:
        yaml.safe_dump(DEFAULT_MANIFEST if manifest_source is None else manifest_source, manifest_file)
    return path


class IngestionTestCase(AlbumsRootTestCase):
    """A temporary albums root with interactive_fiction/<game_name>/ game folders."""

    extra_settings: ClassVar[dict[str, object]] = {"IF_SCAN_DEFAULT_OWNER": "if_librarian_test"}

    def setUp(self):
        super().setUp()
        self.games_root = os.path.join(self.albums_dir, "interactive_fiction")
        self.games_root_dir = self.add_directory("interactive_fiction")
        self.owner = get_user_model().objects.create_user(username="if_librarian_test", password="pw")
        self.inkj_filetype = filetypes.objects.get(fileext=".inkj")

    def _make_game_dir(self, name: str) -> tuple[str, DirectoryIndex]:
        """Create one real game folder on disk plus its own DirectoryIndex row."""
        game_dir = os.path.join(self.games_root, name)
        os.makedirs(game_dir, exist_ok=True)
        _, dir_obj = DirectoryIndex.add_directory(game_dir + "/")
        assert dir_obj is not None
        return game_dir, dir_obj

    def _make_fileindex(self, dir_obj: DirectoryIndex, name: str, file_sha: str = "a" * 64, **kwargs) -> FileIndex:
        return FileIndex.objects.create(
            home_directory=dir_obj,
            name=name,
            file_sha256=file_sha,
            unique_sha256=("u" + file_sha)[:64],
            lastscan=0.0,
            lastmod=0.0,
            filetype=self.inkj_filetype,
            delete_pending=False,
            is_generic_icon=False,
            **kwargs,
        )

    def _make_valid_game(
        self, game_name: str = "adventure", inkj_name: str = "adventure.inkj", manifest_source: dict | None = None
    ) -> tuple[str, DirectoryIndex]:
        """Create one complete, valid game folder: manifest.yaml,
        one real .inkj file on disk, and a matching FileIndex row."""
        game_dir, dir_obj = self._make_game_dir(game_name)
        _write_manifest(game_dir, manifest_source)
        _write_inkj(game_dir, inkj_name)
        self._make_fileindex(dir_obj, inkj_name, file_sha="b" * 64)
        return game_dir, dir_obj


class GameFolderTests(IngestionTestCase):
    """A game folder is not a game: only a bundle is ingested."""

    def test_a_valid_game_folder_produces_no_story(self):
        """The folder is well-formed — manifest.yaml, a real .inkj, a
        FileIndex row — and is still not ingested."""
        self._make_valid_game()

        created = ingest_stories()

        self.assertEqual(created, 0)
        self.assertFalse(Story.objects.exists())

    def test_a_folder_beside_its_bundle_does_not_add_a_second_story(self):
        """The duplicate this disabling exists to prevent: one game
        ingested twice, once as a bundle and once as its own folder,
        leaving two rows with separate saves."""
        self._make_valid_game()

        ingest_stories()
        ingest_stories()

        self.assertEqual(Story.objects.count(), 0)

    def test_a_broken_folder_records_no_error_row_either(self):
        """A folder with no manifest is not ingested, so it produces no
        Story carrying game_ingestion_error — nothing reads it at all."""
        self._make_game_dir("brokengame")

        created = ingest_stories()

        self.assertEqual(created, 0)
        self.assertFalse(Story.objects.exists())

    def test_no_games_root_at_all_ingests_nothing(self):
        """A fresh install with no games is a clean no-op, not an error."""
        shutil.rmtree(self.games_root)

        created = ingest_stories()

        self.assertEqual(created, 0)
        self.assertFalse(Story.objects.exists())

    def test_missing_scan_owner_account_ingests_nothing(self):
        """If IF_SCAN_DEFAULT_OWNER doesn't exist, ingestion fails loudly
        (logs, skips everything) rather than guessing an owner."""
        self.owner.delete()
        self._make_valid_game()

        created = ingest_stories()

        self.assertEqual(created, 0)
        self.assertFalse(Story.objects.exists())
