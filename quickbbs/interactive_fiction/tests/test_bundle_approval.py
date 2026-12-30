"""Which bundles may run their code: new, refused, approved and disabled games, and bundles found by name and place."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar
from unittest import mock

import yaml
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from ink_engine.bundler import build_bundle, select_bundle_contents

from interactive_fiction.bundle_media import close_all_bundles
from interactive_fiction.engine_api import canonical_game_path, clear_api_descriptor_cache, discover_api_descriptors
from interactive_fiction.engine_services import _game_module, bindings_for, play_layout_for
from interactive_fiction.ingestion import _ingest_one_bundle, ingest_stories
from interactive_fiction.models import PLAY_LAYOUTS, EngineAPI, Story, sync_engine_apis
from interactive_fiction.tests.bundle_fixtures import write_game_directory
from quickbbs.tests.albums_root import AlbumsRootTestCase
from thumbnails.engine.exceptions import MediaProcessingError

_PLUGIN = """from ink_engine.plugin import Plugin
PLUGIN = Plugin(name="{name}", display_name="Approval", bindings={{"measure": len}})
"""


class BundleApprovalTestCase(AlbumsRootTestCase):
    """Bundles placed under a temporary games root, and the scan's owner account."""

    def setUp(self):
        super().setUp()
        self.games_root = Path(self.albums_dir) / "interactive_fiction"
        self.games_root.mkdir()
        self.marker = Path(self.temp_dir) / "code_ran"
        self.owner = get_user_model().objects.create_superuser(username="approval_owner", password="pw")
        clear_api_descriptor_cache()
        self.addCleanup(clear_api_descriptor_cache)
        self.addCleanup(close_all_bundles)
        modules_before = set(sys.modules)
        self.addCleanup(lambda: [sys.modules.pop(name) for name in set(sys.modules) - modules_before if name.startswith("approval")])

    def _place(self, name: str, *, version: str = "1.0", code: str = "", folder: str = "", sidebar: str = "", **manifest: object) -> Path:
        """Write the bundle `name`.zip, replacing any earlier one, and return its path."""
        source = write_game_directory(Path(self.temp_dir) / "sources" / name, version=version)
        (source / "__init__.py").write_text(code, encoding="utf-8")
        if sidebar:
            (source / "sidebar.py").write_text(sidebar, encoding="utf-8")
        fields = yaml.safe_load((source / "manifest.yaml").read_text(encoding="utf-8"))
        fields.update({"NEW_GAME_FIELDS": [], **manifest})
        (source / "manifest.yaml").write_text(yaml.safe_dump(fields), encoding="utf-8")
        target = self.games_root / folder / f"{name}.zip"
        target.parent.mkdir(exist_ok=True)
        target.unlink(missing_ok=True)
        return build_bundle(select_bundle_contents(source), target)

    def _story(self, bundle: Path) -> Story:
        return Story.objects.get(source_fqfn=str(canonical_game_path(bundle)))

    def _ingest_trusted(self, bundle: Path) -> Story:
        """Ingest a bundle and mark its story trusted, as an administrator would."""
        self.assertTrue(_ingest_one_bundle(self.owner, bundle))
        story = self._story(bundle)
        story.is_engine_trusted = True
        story.save(update_fields=["is_engine_trusted"])
        return story

    def _code_that_marks(self) -> str:
        return f"open({str(self.marker)!r}, 'w', encoding='utf-8').close()\n"


class RefusedBundleTests(BundleApprovalTestCase):
    """A trusted bundle that changed under the same version."""

    def setUp(self):
        super().setUp()
        story = self._ingest_trusted(self._place("approvalgame"))
        self.bundle = self._place("approvalgame", code=self._code_that_marks())
        self.assertFalse(_ingest_one_bundle(self.owner, self.bundle))
        self.story = story
        self.story.refresh_from_db()

    def test_its_code_does_not_run(self):
        """Plugin discovery, which the same scan runs, leaves a refused game out."""
        self.assertFalse(self.story.is_available)
        sync_engine_apis()
        self.assertFalse(self.marker.exists())

    def test_an_administrator_can_approve_the_new_contents(self):
        """The admin action makes it available, untrusted, and the next scan agrees."""
        client = Client()
        client.force_login(self.owner)
        data = {"action": "approve_new_contents", "_selected_action": [self.story.pk]}
        response = client.post(reverse("admin:interactive_fiction_story_changelist"), data, secure=True, follow=True)
        self.assertContains(response, "is available again")
        for _scan in range(2):
            self.story.refresh_from_db()
            self.assertEqual((self.story.is_available, self.story.is_engine_trusted, self.story.game_ingestion_error), (True, False, ""))
            self.assertTrue(_ingest_one_bundle(self.owner, self.bundle))
        self.assertFalse(self.marker.exists())


class NewVersionTests(BundleApprovalTestCase):
    """A bundle whose `GAME_VERSION` changed, and one that did not change."""

    def test_a_new_version_loses_its_trust(self):
        """The approval was for the old code."""
        story = self._ingest_trusted(self._place("approvalgame"))
        self.assertTrue(_ingest_one_bundle(self.owner, self._place("approvalgame", version="2.0", code=self._code_that_marks())))
        story.refresh_from_db()
        self.assertEqual((story.is_available, story.is_engine_trusted, story.game_version), (True, False, "2.0"))
        discover_api_descriptors()
        self.assertFalse(self.marker.exists())

    def test_an_unchanged_bundle_keeps_its_trust(self):
        """A rescan of the same file withdraws nothing."""
        bundle = self._place("approvalgame")
        story = self._ingest_trusted(bundle)
        self.assertTrue(_ingest_one_bundle(self.owner, bundle))
        story.refresh_from_db()
        self.assertTrue(story.is_engine_trusted)

    def test_a_failed_update_is_recorded_on_the_story_and_cleared_by_the_next_version(self):
        """One game has one row throughout."""
        self._ingest_trusted(self._place("approvalgame"))
        bundle = self._place("approvalgame", version="2.0", GAME_TITLE="t" * 256)
        self.assertFalse(_ingest_one_bundle(self.owner, bundle))
        story = Story.objects.get()
        self.assertFalse(story.is_available)
        self.assertIn("GAME_TITLE is longer than 255", story.game_ingestion_error)
        self.assertTrue(_ingest_one_bundle(self.owner, self._place("approvalgame", version="3.0")))
        story = Story.objects.get()
        self.assertEqual((story.is_available, story.game_ingestion_error), (True, ""))

    def test_an_old_error_row_beside_a_working_story_is_removed(self):
        """A successful ingestion clears a placeholder an earlier failure left."""
        bundle = self._place("approvalgame")
        self._ingest_trusted(bundle)
        placeholder = f"{canonical_game_path(bundle)}/__game_folder__"
        Story.objects.create(owner=self.owner, title="x", slug="x", compiled_json={}, source_fqfn=placeholder, is_available=False)
        self.assertTrue(_ingest_one_bundle(self.owner, bundle))
        self.assertEqual(Story.objects.count(), 1)

    def test_a_game_disabled_in_admin_stays_disabled(self):
        """Neither a rescan nor a new version makes it available."""
        self._ingest_trusted(self._place("approvalgame"))
        Story.objects.update(is_available=False)
        for version in ("1.0", "2.0"):
            self.assertFalse(_ingest_one_bundle(self.owner, self._place("approvalgame", version=version)))
            self.assertFalse(Story.objects.get().is_available)


class ScanSurvivesOneBadBundleTests(BundleApprovalTestCase):
    """One unusual bundle does not stop the bundles after it."""

    extra_settings: ClassVar[dict[str, object]] = {"IF_SCAN_DEFAULT_OWNER": "approval_owner"}

    def test_a_long_title_gets_a_shorter_slug(self):
        """A title longer than the slug column is ingested."""
        story_title = "The very long and winding title of a perfectly ordinary story"
        bundle = self._place("approvalgame", GAME_TITLE=story_title)
        self.assertTrue(_ingest_one_bundle(self.owner, bundle))
        story = self._story(bundle)
        self.assertEqual(story.title, story_title)
        self.assertLessEqual(len(story.slug), 50)

    def test_an_unreadable_cover_leaves_the_game_without_one(self):
        """Both games are ingested when the thumbnailer cannot read their covers."""
        for name in ("approvala", "approvalb"):
            self._place(name)
        with (
            mock.patch("interactive_fiction.bundle_media.cover_member", return_value="hero/portrait.jpg"),
            mock.patch("interactive_fiction.bundle_media.create_thumbnails_from_bytes", side_effect=MediaProcessingError("unreadable")),
        ):
            self.assertEqual(ingest_stories(), 2)
        self.assertFalse(Story.objects.exclude(cover_thumbnail=None).exists())


class BundleLookupTests(BundleApprovalTestCase):
    """A bundle's plugins and panel are found whatever its name, its folder, or the process that trusted it."""

    def test_a_bundle_with_capitals_in_its_name_is_discovered(self):
        """The file keeps its capitals while the Story row stores it lowercased."""
        self._ingest_trusted(self._place("ApprovalMixed", code=_PLUGIN.format(name="approval_mixed")))
        self.addCleanup(sys.modules.pop, "ApprovalMixed", None)
        self.assertIn("approval_mixed", discover_api_descriptors())

    def test_trust_given_by_another_process_is_seen(self):
        """A queryset update sends no signal, as a change made in another process sends none here."""
        bundle = self._place("approvalgame", code=_PLUGIN.format(name="approval_other"), REQUIRED_PLUGINS=["approval_other"])
        _ingest_one_bundle(self.owner, bundle)
        self.assertNotIn("approval_other", discover_api_descriptors())
        EngineAPI.objects.create(name="approval_other", display_name="Approval", is_enabled=True)
        Story.objects.update(is_engine_trusted=True)
        self.assertIn("measure", bindings_for(self._story(bundle), {}))
        Story.objects.update(is_engine_trusted=False)
        self.assertNotIn("approval_other", discover_api_descriptors())

    def test_a_bundle_alone_in_a_folder_keeps_its_layout_and_panel(self):
        """The bundle answers for itself; its folder holds nothing else."""
        bundle = self._place("approvalgame", folder="anotherfolder", sidebar="PANEL = 'from the bundle'\n", PLAY_LAYOUT="three_column")
        story = self._ingest_trusted(bundle)
        self.assertEqual(play_layout_for(story), PLAY_LAYOUTS["three_column"])
        self.assertEqual(_game_module(story, "sidebar").PANEL, "from the bundle")
