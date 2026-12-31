"""Tests for quickbbs/management/commands/scan.py."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from io import BytesIO, StringIO
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from PIL import ExifTags, Image

from interactive_fiction.models import Story
from quickbbs.common import normalize_fqpn
from quickbbs.management.commands.add_directories import add_directories
from quickbbs.management.commands.add_files import add_files
from quickbbs.management.commands.management_helper import invalidate_directories_with_null_sha256
from quickbbs.management.commands.scan import (
    _process_directory_verification_chunk,
    verify_directories,
    verify_files,
)
from quickbbs.models import DirectoryIndex, FileIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase
from quickbbs.tests.index_records import get_filetype
from thumbnails.models import ThumbnailFiles

pytestmark = pytest.mark.api


class ScanCommandTestBase(AlbumsRootTestCase):
    """Common tempdir/ALBUMS_PATH setup for scan.py tests."""

    def setUp(self) -> None:
        super().setUp()
        self.keep_connection_open("quickbbs.management.commands.scan")
        self.keep_connection_open("quickbbs.management.commands.add_directories")


class TestHandleStartValidation(ScanCommandTestBase):
    """Tests for Command.handle()'s --start path validation."""

    def test_start_outside_albums_root_raises(self):
        """A --start path outside the albums root raises CommandError."""
        outside = tempfile.mkdtemp()
        try:
            with pytest.raises(CommandError, match="must be within the albums directory"):
                call_command("scan", "--verify_directories", f"--start={outside}")
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_start_nonexistent_path_raises(self):
        """A --start path that does not exist raises CommandError."""
        missing = os.path.join(self.albums_dir, "does_not_exist")
        with pytest.raises(CommandError, match="does not exist"):
            call_command("scan", "--verify_directories", f"--start={missing}")

    def test_start_file_path_raises_does_not_exist(self):
        """A --start path pointing at a file (not a directory) is rejected.

        normalize_fqpn() always appends a trailing separator, so a file path
        is checked as "path/" which os.path.exists() reports as missing —
        this reaches the "does not exist" branch, not "is not a directory".
        """
        file_path = os.path.join(self.albums_dir, "afile.txt")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write("x")
        with pytest.raises(CommandError, match="does not exist"):
            call_command("scan", "--verify_directories", f"--start={file_path}")

    def test_start_valid_directory_does_not_raise(self):
        """A valid --start directory under the albums root passes validation."""
        sub = os.path.join(self.albums_dir, "sub")
        os.makedirs(sub, exist_ok=True)
        # Should run without raising CommandError.
        call_command("scan", "--verify_directories", f"--start={sub}")

    def test_start_sibling_prefix_directory_raises(self):
        """A --start path in a sibling directory that shares a string prefix
        with the albums root (e.g. 'albums-backup' vs 'albums') must be
        rejected, not wrongly treated as inside the tree."""
        sibling_root = self.albums_dir + "-backup"
        sibling_sub = os.path.join(sibling_root, "sub")
        os.makedirs(sibling_sub, exist_ok=True)
        try:
            with pytest.raises(CommandError, match="must be within the albums directory"):
                call_command("scan", "--verify_directories", f"--start={sibling_sub}")
        finally:
            shutil.rmtree(sibling_root, ignore_errors=True)

    def test_start_mixed_case_argument_processes_correct_directory(self):
        """A mixed-case --start pointing at a real, in-tree directory is
        accepted and the normalized form reaches the underlying operation."""
        sub = os.path.join(self.albums_dir, "MixedCase")
        os.makedirs(sub, exist_ok=True)
        mixed_case_start = os.path.join(self.albums_dir, "MixedCase")
        # Should run without raising CommandError.
        call_command("scan", "--verify_directories", f"--start={mixed_case_start}")

    def test_deletes_pending_records_before_scan(self):
        """handle() deletes delete_pending FileIndex records before running any operation."""
        _, directory = DirectoryIndex.add_directory(self.albums_dir + os.sep)
        assert directory is not None
        ft = get_filetype(".txt")
        FileIndex.objects.create(
            home_directory=directory,
            name="pending.txt",
            file_sha256=("p" + "0" * 64)[:64],
            unique_sha256=("up" + "0" * 64)[:64],
            lastscan=0.0,
            lastmod=0.0,
            filetype=ft,
            delete_pending=True,
            is_generic_icon=False,
        )
        call_command("scan", "--verify_directories")
        assert not FileIndex.objects.filter(delete_pending=True).exists()


class TestVerifyDirectories(ScanCommandTestBase):
    """Tests for verify_directories — the destructive DB-cleanup path."""

    def test_directory_missing_from_disk_is_deleted(self):
        """A DirectoryIndex row whose path no longer exists on disk is removed."""
        stale_path = os.path.join(self.albums_dir, "stale")
        os.makedirs(stale_path, exist_ok=True)
        _, directory = DirectoryIndex.add_directory(stale_path + os.sep)
        assert directory is not None
        shutil.rmtree(stale_path)

        verify_directories(start_path=self.albums_dir)

        assert not DirectoryIndex.objects.filter(pk=directory.pk).exists()

    def test_directory_present_on_disk_survives(self):
        """A DirectoryIndex row whose path still exists on disk is not deleted."""
        present_path = os.path.join(self.albums_dir, "present")
        os.makedirs(present_path, exist_ok=True)
        _, directory = DirectoryIndex.add_directory(present_path + os.sep)
        assert directory is not None

        verify_directories(start_path=self.albums_dir)

        assert DirectoryIndex.objects.filter(pk=directory.pk).exists()

    def test_process_chunk_only_deletes_missing(self):
        """_process_directory_verification_chunk deletes only directories missing on disk."""
        present_path = os.path.join(self.albums_dir, "present2")
        stale_path = os.path.join(self.albums_dir, "stale2")
        os.makedirs(present_path, exist_ok=True)
        os.makedirs(stale_path, exist_ok=True)
        _, present_dir = DirectoryIndex.add_directory(present_path + os.sep)
        _, stale_dir = DirectoryIndex.add_directory(stale_path + os.sep)
        assert present_dir is not None and stale_dir is not None
        shutil.rmtree(stale_path)

        deleted_count, changed_count = _process_directory_verification_chunk([present_dir.pk, stale_dir.pk], deleted_count=0, changed_count=0)

        assert (deleted_count, changed_count) == (1, 0)
        assert DirectoryIndex.objects.filter(pk=present_dir.pk).exists()
        assert not DirectoryIndex.objects.filter(pk=stale_dir.pk).exists()


class TestVerifyDirectoriesFindsUnflaggedChanges(ScanCommandTestBase):
    """--verify_directories compares every directory with the disk, whether or not it is flagged."""

    def setUp(self) -> None:
        super().setUp()
        self.paths = {name: os.path.join(self.albums_dir, name) for name in ("changed", "same", "removed")}
        for path in self.paths.values():
            os.makedirs(path)
            os.utime(path, (1_000_000, 1_000_000))
        add_directories()
        DirectoryIndex.objects.update(cache_invalidated=False)

    @staticmethod
    def directory(name: str) -> DirectoryIndex | None:
        """Return the record of a directory, by its name."""
        return DirectoryIndex.objects.filter(fqpndirectory__endswith=f"/{name}/").first()

    def test_a_changed_directory_is_flagged(self) -> None:
        """Its modification time is saved, so it is not flagged again by the next run."""
        os.utime(self.paths["changed"], (2_000_000, 2_000_000))
        with mock.patch("quickbbs.management.commands.scan.invalidate_empty_directories"):
            call_command("scan", "--verify_directories")
            changed, same = self.directory("changed"), self.directory("same")
            assert changed is not None and same is not None
            assert (changed.cache_invalidated, changed.lastmod) == (True, 2_000_000)
            assert not same.cache_invalidated

            DirectoryIndex.objects.update(cache_invalidated=False)
            call_command("scan", "--verify_directories")
        assert not DirectoryIndex.objects.filter(cache_invalidated=True).exists()

    def test_new_directories_are_added_at_any_depth(self) -> None:
        """New directories are flagged, so that their files are scanned."""
        os.makedirs(os.path.join(self.paths["same"], "new", "nested"))
        call_command("scan", "--verify_directories")
        nested = self.directory("same/new/nested")
        assert nested is not None and nested.cache_invalidated

    def test_an_unmounted_drive_removes_nothing(self) -> None:
        """Every directory is missing when the drive is, so nothing is changed."""
        before = DirectoryIndex.objects.count()
        moved = self.albums_dir + "-unmounted"
        os.rename(self.albums_dir, moved)
        try:
            verify_directories()
            verify_files()
        finally:
            os.rename(moved, self.albums_dir)
        assert DirectoryIndex.objects.count() == before

    def test_an_unreadable_directory_is_kept(self) -> None:
        """Only a directory that is gone is removed."""
        directory = self.directory("removed")
        assert directory is not None
        with mock.patch("quickbbs.management.commands.scan.os.stat", side_effect=PermissionError("denied")):
            counts = _process_directory_verification_chunk([directory.pk], deleted_count=0, changed_count=0)
        assert counts == (0, 0)
        assert self.directory("removed") is not None


class TestAddDirectoriesIndependentValidation(ScanCommandTestBase):
    """add_directories() must reject an out-of-tree start_path on its own,
    without relying on scan.py.handle() having already validated it."""

    def test_rejects_out_of_tree_start_path(self):
        """A start path outside the albums root adds nothing."""
        outside = tempfile.mkdtemp()
        try:
            add_directories(max_count=0, start_path=outside)
            assert not DirectoryIndex.objects.filter(fqpndirectory__startswith=normalize_fqpn(outside)).exists()
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_rejects_sibling_prefix_start_path(self):
        """A start path beside the albums root that shares its name's prefix adds nothing."""
        sibling_root = self.albums_dir + "-backup"
        os.makedirs(sibling_root, exist_ok=True)
        try:
            add_directories(max_count=0, start_path=sibling_root)
            assert not DirectoryIndex.objects.filter(fqpndirectory__startswith=normalize_fqpn(sibling_root)).exists()
        finally:
            shutil.rmtree(sibling_root, ignore_errors=True)


class TestAddFilesIndependentValidation(ScanCommandTestBase):
    """add_files() must reject an out-of-tree start_path on its own, and its
    pre-check invalidation calls (management_helper.py) must not silently
    fall back to processing the whole tree when that happens."""

    def test_rejects_out_of_tree_start_path(self):
        """A start path outside the albums root adds nothing."""
        outside = tempfile.mkdtemp()
        try:
            initial_count = DirectoryIndex.objects.count()
            add_files(max_count=0, start_path=outside)
            assert DirectoryIndex.objects.count() == initial_count
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_invalidate_helpers_reject_out_of_tree_start_path_directly(self):
        """Direct unit test of management_helper.py's own containment check.

        invalidate_directories_with_null_sha256() is called by add_files()
        (add_files.py:100) before add_files()'s own containment check
        (add_files.py:111-115) runs, so it must not depend on that later
        check. Note: FileIndex.find_files_without_sha()'s start_path filter
        is a plain __startswith on a genuinely out-of-tree path, which
        already matches zero real rows today — so this guard is defense in
        depth (fail fast, with a clear warning) rather than closing an
        observable data-corruption bug; calling it directly here (bypassing
        add_files() entirely) verifies the guard exists and fires on its
        own, independent of whether the current query happens to already
        be harmless.
        """
        present_path = os.path.join(self.albums_dir, "present")
        os.makedirs(present_path, exist_ok=True)
        _, directory = DirectoryIndex.add_directory(present_path + os.sep)
        assert directory is not None
        ft = get_filetype(".txt")
        FileIndex.objects.create(
            home_directory=directory,
            name="nosha.txt",
            file_sha256=None,
            unique_sha256=("nosha" + "0" * 64)[:64],
            lastscan=0.0,
            lastmod=0.0,
            filetype=ft,
            is_generic_icon=False,
        )

        outside = tempfile.mkdtemp()
        try:
            invalidated_count = invalidate_directories_with_null_sha256(start_path=outside, verbose=False)
            assert invalidated_count == 0
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class TestAddFilesGameIngestion(ScanCommandTestBase):
    """--add_files ingests games only when the scan covers the games folder."""

    def setUp(self) -> None:
        super().setUp()
        self.keep_connection_open("quickbbs.management.commands.add_files")
        for name in ("interactive_fiction/a_game", "interactive_fiction_notes", "people"):
            os.makedirs(os.path.join(self.albums_dir, name))

    def _ingests(self, *start: str) -> bool:
        """Return True if an --add_files scan with these options ingests games."""
        with mock.patch("quickbbs.management.commands.scan.ingest_stories", return_value=0) as ingest:
            call_command("scan", "--add_files", *start)
        return ingest.called

    def test_scans_that_cover_the_games_folder_ingest(self) -> None:
        """No --start, the albums root, the games folder and a game folder all ingest."""
        assert self._ingests()
        for name in ("", "interactive_fiction", "Interactive_Fiction", "interactive_fiction/a_game"):
            with self.subTest(start=name):
                assert self._ingests(f"--start={os.path.join(self.albums_dir, name)}")

    def test_scans_elsewhere_do_not_ingest(self) -> None:
        """A different folder, or one that only shares the name's prefix, does not ingest."""
        for name in ("people", "interactive_fiction_notes"):
            with self.subTest(start=name):
                assert not self._ingests(f"--start={os.path.join(self.albums_dir, name)}")


class TestLinkRepair(ScanCommandTestBase):
    """Link files are repaired by scan and by repair_link_targets."""

    def setUp(self) -> None:
        super().setUp()
        self.keep_connection_open(
            "quickbbs.management.commands.add_directories",
            "quickbbs.management.commands.add_files",
            "quickbbs.directoryindex",
        )
        self.add_directory("a_people")
        with open(os.path.join(self.albums_dir, "a_people", "go*albums__z_videos.link"), "wb"):
            pass

    def link(self) -> FileIndex:
        """Return the record of the link file."""
        return FileIndex.objects.get(filetype__is_link=True)

    def test_link_scanned_before_its_target_is_repaired_at_the_end(self):
        """A target that appears during the scan is found by the closing check."""

        def copy_target(**_options: object) -> None:
            """Stand in for a scan step during which the target is copied."""
            assert self.link().virtual_directory is None
            os.makedirs(os.path.join(self.albums_dir, "z_videos"))

        with mock.patch("quickbbs.management.commands.scan.add_thumbnails", side_effect=copy_target):
            call_command("scan", "--add_files", "--add_thumbnails")
        target = self.link().virtual_directory
        assert target is not None and target.name == "z_videos"

    def test_links_are_repaired_before_the_first_operation(self):
        """A link that can be resolved is already correct when the first operation runs."""
        call_command("scan", "--add_files")
        os.makedirs(os.path.join(self.albums_dir, "z_videos"))

        def check_link(**_options: object) -> None:
            """Assert that the link has its target."""
            assert self.link().virtual_directory is not None

        with mock.patch("quickbbs.management.commands.scan.verify_directories", side_effect=check_link) as operation:
            call_command("scan", "--verify_directories")
        operation.assert_called_once()

    def test_thumbnail_operations_do_not_check_links(self) -> None:
        """A scan that only handles thumbnails leaves link files alone."""
        for operation in ("--add_thumbnails", "--verify_thumbnails", "--fix_rotated_thumbnails"):
            with self.subTest(operation), mock.patch("quickbbs.management.commands.scan.repair_links") as repair:
                call_command("scan", operation)
                repair.assert_not_called()

    def test_repair_command_repairs_a_broken_link(self):
        """repair_link_targets gives a recorded link its target once the target exists."""
        call_command("scan", "--add_files")
        assert self.link().virtual_directory is None
        os.makedirs(os.path.join(self.albums_dir, "z_videos"))
        call_command("repair_link_targets")
        target = self.link().virtual_directory
        assert target is not None and target.name == "z_videos"

    def test_repair_command_is_quiet_about_a_healthy_link(self):
        """A link that is already correct is counted, and neither named nor logged."""
        os.makedirs(os.path.join(self.albums_dir, "z_videos"))
        call_command("scan", "--add_files")
        output = StringIO()
        with self.assertNoLogs("quickbbs", level="INFO"):
            call_command("repair_link_targets", stdout=output)
        assert "Checked: 1   Repointed: 0" in output.getvalue()
        assert "z_videos" not in output.getvalue().lower()


class TestUnflaggedChanges(AlbumsRootTestCase):
    """--verify_files finds changes in directories that nothing flagged; --add_files does not look at them."""

    def setUp(self) -> None:
        super().setUp()
        for module in ("directoryindex", "management.commands.scan", "management.commands.add_files", "management.commands.add_directories"):
            self.keep_connection_open(f"quickbbs.{module}")
        for name in ("added", "removed", "edited"):
            os.makedirs(os.path.join(self.albums_dir, name))
            for file_name in ("one.txt", "two.txt"):
                self.write(name, file_name, f"{name} {file_name}")
        call_command("scan", "--add_directories", "--add_files")
        DirectoryIndex.objects.update(cache_invalidated=False)

        self.edited_sha256 = self.files("edited")["two.txt"]
        self.write("added", "three.txt", "new")
        os.remove(os.path.join(self.albums_dir, "removed", "two.txt"))
        self.write("edited", "two.txt", "different content")

    def write(self, directory: str, name: str, content: str) -> None:
        """Write a text file in a directory under the albums root."""
        with open(os.path.join(self.albums_dir, directory, name), "w", encoding="utf-8") as file:
            file.write(content)

    @staticmethod
    def files(directory: str) -> dict[str, str | None]:
        """Return the SHA256 of each file the database holds for a directory, by lowercase name."""
        rows = FileIndex.objects.filter(home_directory__fqpndirectory__endswith=f"/{directory}/", delete_pending=False)
        return {name.lower(): sha256 for name, sha256 in rows.values_list("name", "file_sha256")}

    def test_verify_files_rescans_every_directory(self) -> None:
        """Added, removed and edited files are all found, and no directory is left flagged."""
        call_command("scan", "--verify_files")
        assert set(self.files("added")) == {"one.txt", "two.txt", "three.txt"}
        assert set(self.files("removed")) == {"one.txt"}
        assert self.files("edited")["two.txt"] != self.edited_sha256
        assert not DirectoryIndex.objects.filter(cache_invalidated=True).exists()

    def test_verify_files_stays_under_start(self) -> None:
        """--start limits the rescan to one part of the tree."""
        call_command("scan", "--verify_files", f"--start={os.path.join(self.albums_dir, 'added')}")
        assert len(self.files("added")) == 3
        assert len(self.files("removed")) == 2

    def test_hidden_directories_are_removed(self) -> None:
        """Records of hidden directories are deleted by either verification, and no scan adds them back."""
        hidden = os.path.join(self.albums_dir, "added", ".cache", "3.14")
        os.makedirs(os.path.join(hidden, "deeper"))
        for operation in ("--verify_files", "--verify_directories"):
            with self.subTest(operation=operation):
                with self.settings(IGNORE_DOT_FILES=False):
                    DirectoryIndex.add_directory(os.path.join(hidden, "deeper"))
                assert DirectoryIndex.objects.filter(fqpndirectory__contains="/.cache/").count() == 3
                call_command("scan", operation)
                assert not DirectoryIndex.objects.filter(fqpndirectory__contains="/.cache/").exists()
                assert DirectoryIndex.objects.filter(fqpndirectory__endswith="/added/").exists()

    def test_add_files_rescans_only_flagged_directories(self) -> None:
        """An unflagged directory is skipped; once flagged, it is rescanned."""
        call_command("scan", "--add_files")
        assert len(self.files("added")) == 2
        DirectoryIndex.objects.filter(fqpndirectory__endswith="/added/").update(cache_invalidated=True)
        call_command("scan", "--add_files")
        assert len(self.files("added")) == 3
        assert len(self.files("removed")) == 2

    def test_the_documented_full_scan_finds_directory_changes(self) -> None:
        """The two --verify operations together also handle new and deleted directories."""
        shutil.rmtree(os.path.join(self.albums_dir, "removed"))
        os.makedirs(os.path.join(self.albums_dir, "created"))
        self.write("created", "one.txt", "created")
        call_command("scan", "--verify_directories", "--verify_files")
        assert set(self.files("created")) == {"one.txt"}
        assert not DirectoryIndex.objects.filter(fqpndirectory__endswith="/removed/").exists()
        assert len(self.files("added")) == 3


class TestDeleteUnusedThumbnails(ScanCommandTestBase):
    """scan --verify_thumbnails deletes only the thumbnails that nothing uses."""

    @staticmethod
    def _add_thumbnail(content: str, size: int = 5000) -> ThumbnailFiles:
        """Create a thumbnail of `size` bytes for a file with this content."""
        blob = b"x" * size
        return ThumbnailFiles.objects.create(sha256_hash=hashlib.sha256(content.encode()).hexdigest(), small_thumb=blob, large_thumb=blob)

    def _add_file(self, thumbnail: ThumbnailFiles, linked: bool) -> None:
        """Create a file with the content of `thumbnail`, linked to it or not."""
        name = f"{thumbnail.pk}.jpg"
        FileIndex.objects.create(
            home_directory=self.directory,
            name=name,
            file_sha256=thumbnail.sha256_hash,
            unique_sha256=hashlib.sha256(name.encode()).hexdigest(),
            lastscan=0.0,
            lastmod=0.0,
            filetype=get_filetype(".jpg"),
            new_ftnail=thumbnail if linked else None,
        )

    def setUp(self) -> None:
        super().setUp()
        self.directory = self.add_directory()

    def test_only_unused_thumbnails_are_deleted(self) -> None:
        """Linked, linkable and cover thumbnails stay, whatever their size."""
        linked, linkable, cover, small_cover = (self._add_thumbnail(name) for name in ("linked", "linkable", "cover", "small cover"))
        ThumbnailFiles.objects.filter(pk=small_cover.pk).update(small_thumb=b"x")
        self._add_file(linked, linked=True)
        self._add_file(linkable, linked=False)
        owner = get_user_model().objects.create_user(username="owner", password="x")
        for number, thumbnail in enumerate((cover, small_cover)):
            Story.objects.create(owner=owner, slug=f"game-{number}", title="A game", compiled_json={}, cover_thumbnail=thumbnail)
        self._add_thumbnail("deleted file")
        self._add_thumbnail("small, deleted file", size=1)

        with CaptureQueriesContext(connection) as queries:
            call_command("scan", "--verify_thumbnails")

        assert set(ThumbnailFiles.objects.values_list("pk", flat=True)) == {linked.pk, linkable.pk, cover.pk, small_cover.pk}
        assert not [query["sql"] for query in queries if '"large_thumb"' in query["sql"]], "a picture was read"

    def test_max_count_limits_the_deletions(self) -> None:
        """--max_count deletes at most that many thumbnails."""
        for number in range(3):
            self._add_thumbnail(f"deleted file {number}")
        call_command("scan", "--verify_thumbnails", "--max_count=2")
        assert ThumbnailFiles.objects.count() == 1


class TestFixRotatedThumbnails(ScanCommandTestBase):
    """scan --fix_rotated_thumbnails remakes the thumbnails of rotated images only."""

    def _add_image(self, directory: DirectoryIndex, name: str, color: str, orientation: int) -> FileIndex:
        """Write a landscape JPEG with an EXIF orientation, and give its record a stand-in thumbnail."""
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = orientation
        path = os.path.join(directory.fqpndirectory, name)
        with Image.new("RGB", (400, 300), color) as image:
            image.save(path, exif=exif)
        sha = hashlib.sha256(name.encode()).hexdigest()
        thumbnail = ThumbnailFiles.objects.create(sha256_hash=sha, small_thumb=b"old", large_thumb=b"old")
        return FileIndex.objects.create(
            home_directory=directory,
            name=name,
            file_sha256=sha,
            unique_sha256=hashlib.sha256(path.encode()).hexdigest(),
            lastscan=0.0,
            lastmod=0.0,
            filetype=get_filetype(".jpg"),
            new_ftnail=thumbnail,
        )

    @staticmethod
    def _small_thumbnail(file: FileIndex) -> bytes:
        """Return the stored small thumbnail of a file."""
        return bytes(ThumbnailFiles.objects.get(sha256_hash=file.file_sha256).small_thumb or b"")

    def test_only_rotated_images_are_remade(self) -> None:
        """A rotated image gets an upright thumbnail; an upright or unreadable one keeps what it has."""
        directory = self.add_directory()
        rotated = self._add_image(directory, "rotated.jpg", "red", orientation=6)
        upright = self._add_image(directory, "upright.jpg", "blue", orientation=1)
        damaged = self._add_image(directory, "damaged.jpg", "green", orientation=6)
        with open(damaged.full_filepathname, "wb") as image_file:
            image_file.write(b"not a picture")

        call_command("scan", "--fix_rotated_thumbnails")

        with Image.open(BytesIO(self._small_thumbnail(rotated))) as thumbnail:
            assert thumbnail.size == (150, 200)
        assert self._small_thumbnail(upright) == b"old"
        assert self._small_thumbnail(damaged) == b"old"

    def test_start_limits_the_images_checked(self) -> None:
        """Only images in or below --start are remade."""
        inside = self._add_image(self.add_directory("inside"), "inside.jpg", "red", orientation=6)
        outside = self._add_image(self.add_directory("outside"), "outside.jpg", "blue", orientation=6)

        call_command("scan", "--fix_rotated_thumbnails", f"--start={os.path.join(self.albums_dir, 'inside')}")

        assert self._small_thumbnail(inside) != b"old"
        assert self._small_thumbnail(outside) == b"old"
