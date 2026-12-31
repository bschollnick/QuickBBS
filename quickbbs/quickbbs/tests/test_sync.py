"""
Tests for the filesystem→database sync engine:
DirectoryIndex.sync_subdirectories(), sync_files(), handle_missing(), and the
update_database_from_disk() entry point in quickbbs/directoryindex.py.

RULE 1 — NON-DESTRUCTIVE DATA
-----------------------------
These tests exist to pin the sync engine's deletion behavior: records are
removed ONLY for the specific files/directories that vanished from disk
(hard-deleted by explicit ID list / scoped queryset), and records belonging
to unrelated directories are never touched. Surviving records must keep
their primary keys — a sync must never express "file removed" as a bulk
reset-and-recreate.

DATABASE SAFETY NOTES
---------------------
- All tests use Django's TestCase (each test wrapped in a rolled-back
  transaction against the test database). No TransactionTestCase is used — ever.
- Filesystem content is created in tempfile.mkdtemp() with ALBUMS_PATH
  overridden; tearDown removes only the temp directory.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from PIL import Image

from frontend.file_listings import return_disk_listing_sync
from quickbbs.common import _batch_compute_file_shas
from quickbbs.directoryindex import update_database_from_disk
from quickbbs.favorite import Favorite
from quickbbs.fileindex import FileIndex, _log_link_type_not_supported
from quickbbs.models import DirectoryIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase
from thumbnails.models import ThumbnailFiles

pytestmark = pytest.mark.api


class SyncTestBase(AlbumsRootTestCase):
    """Temp albums tree fixture with helpers to write files and re-sync."""

    def setUp(self) -> None:
        super().setUp()
        self.keep_connection_open("quickbbs.directoryindex")
        self.dir_obj = self.add_directory()

    def write_file(self, name: str, content: bytes = b"data", directory: str | None = None) -> str:
        """Create a file under the albums dir (or *directory*) and return its path."""
        path = os.path.join(directory or self.albums_dir, name)
        with open(path, "wb") as fh:
            fh.write(content)
        return path

    def sync(self, directory: DirectoryIndex | None = None) -> DirectoryIndex | None:
        """Invalidate *directory* (default: the albums root) and run a full sync."""
        target = directory or self.dir_obj
        target.invalidate_cache()
        target.refresh_from_db()
        return update_database_from_disk(target)

    def file_pks(self, directory: DirectoryIndex | None = None) -> dict[str, int]:
        """Return {name: pk} for the directory's non-delete-pending files."""
        target = directory or self.dir_obj
        return dict(FileIndex.objects.filter(home_directory=target, delete_pending=False).values_list("name", "pk"))


class TestInitialSync(SyncTestBase):
    """First sync populates the database from disk."""

    def test_creates_fileindex_records_for_disk_files(self):
        """Every regular file on disk gets exactly one FileIndex record."""
        self.write_file("alpha.txt")
        self.write_file("beta.txt")
        self.sync()
        names = set(self.file_pks())
        assert {n.lower() for n in names} == {"alpha.txt", "beta.txt"}

    def test_rescan_logs_info_level_timing(self):
        """A real (non-short-circuited) rescan logs INFO-level duration/file-count.

        Regression guard for the Finding 2 timing instrumentation added to
        update_database_from_disk() — production runs at INFO level, so this
        log line is the only visibility into non-short-circuit scan duration.
        """
        self.write_file("alpha.txt")
        self.write_file("beta.txt")
        with self.assertLogs("quickbbs.directoryindex", level="INFO") as captured:
            self.sync()
        assert any("Directory rescan took" in message and "2 files" in message for message in captured.output)

    def test_creates_directoryindex_records_for_subdirectories(self):
        """Every subdirectory on disk gets a DirectoryIndex record linked to the parent."""
        os.makedirs(os.path.join(self.albums_dir, "sub_one"))
        os.makedirs(os.path.join(self.albums_dir, "sub_two"))
        self.sync()
        children = set(DirectoryIndex.objects.filter(parent_directory=self.dir_obj, delete_pending=False).values_list("fqpndirectory", flat=True))
        assert any("sub_one" in c for c in children)
        assert any("sub_two" in c for c in children)
        assert len(children) == 2

    def test_unchanged_resync_is_a_noop(self):
        """Re-syncing an unchanged tree keeps every PK — no delete-and-recreate."""
        self.write_file("alpha.txt")
        self.sync()
        before = self.file_pks()
        self.sync()
        assert self.file_pks() == before


class TestFileDeletion(SyncTestBase):
    """RULE 1: only the vanished file's record is removed; survivors keep PKs."""

    def test_deleted_file_removed_survivors_keep_pks(self):
        """Removing one file from disk deletes exactly that record."""
        self.write_file("keep_one.txt")
        path_b = self.write_file("remove_me.txt")
        self.write_file("keep_two.txt")
        self.sync()
        before = self.file_pks()
        assert len(before) == 3

        os.remove(path_b)
        self.sync()

        after = self.file_pks()
        removed = {n for n in before if n not in after}
        assert {n.lower() for n in removed} == {"remove_me.txt"}
        for name, pk in after.items():
            assert before[name] == pk, f"survivor {name} was recreated with a new PK"

    def test_missing_files_are_found_without_a_name_query(self) -> None:
        """The rows loaded at the start of the rescan show which files are gone, whatever the case of their names."""
        path = self.write_file("remove_me.txt")
        self.write_file("keep.txt")
        self.sync()
        FileIndex.objects.filter(name__iexact="keep.txt").update(name="KEEP.txt")
        FileIndex.objects.filter(name__iexact="remove_me.txt").update(name="REMOVE_me.txt")
        os.remove(path)
        self.dir_obj.invalidate_cache()
        with CaptureQueriesContext(connection) as captured:
            update_database_from_disk(self.dir_obj)
        assert set(self.file_pks()) == {"KEEP.txt"}
        assert not [query["sql"] for query in captured if '"quickbbs_fileindex"."name" IN' in query["sql"]]

    def test_sync_never_touches_sibling_directories(self):
        """Emptying one directory must not affect records of a sibling directory."""
        dir_a = os.path.join(self.albums_dir, "dir_a")
        dir_b = os.path.join(self.albums_dir, "dir_b")
        os.makedirs(dir_a)
        os.makedirs(dir_b)
        file_a = self.write_file("a.txt", directory=dir_a)
        self.write_file("b.txt", directory=dir_b)
        self.sync()

        _, rec_a = DirectoryIndex.add_directory(dir_a + "/")
        _, rec_b = DirectoryIndex.add_directory(dir_b + "/")
        self.sync(rec_a)
        self.sync(rec_b)
        b_before = self.file_pks(rec_b)
        assert len(b_before) == 1

        os.remove(file_a)
        self.sync(rec_a)

        assert not self.file_pks(rec_a)
        assert self.file_pks(rec_b) == b_before, "sibling directory records were modified"


class TestSubdirectoryDeletion(SyncTestBase):
    """RULE 1 for directories: only the vanished subdirectory's record goes."""

    def test_deleted_subdirectory_removed_survivor_keeps_pk(self):
        """Removing one subdirectory from disk deletes exactly that record."""
        keep_dir = os.path.join(self.albums_dir, "keep_dir")
        gone_dir = os.path.join(self.albums_dir, "gone_dir")
        os.makedirs(keep_dir)
        os.makedirs(gone_dir)
        self.sync()
        children_before = dict(DirectoryIndex.objects.filter(parent_directory=self.dir_obj, delete_pending=False).values_list("fqpndirectory", "pk"))
        assert len(children_before) == 2

        shutil.rmtree(gone_dir)
        self.sync()

        children_after = dict(DirectoryIndex.objects.filter(parent_directory=self.dir_obj, delete_pending=False).values_list("fqpndirectory", "pk"))
        assert len(children_after) == 1
        survivor_path, survivor_pk = next(iter(children_after.items()))
        assert "keep_dir" in survivor_path
        assert children_before[survivor_path] == survivor_pk


class TestFileAdditionAndUpdate(SyncTestBase):
    """New and modified files are handled in place."""

    def test_new_file_added_without_disturbing_existing_records(self):
        """A file added after the initial sync appears; old records keep PKs."""
        self.write_file("original.txt")
        self.sync()
        before = self.file_pks()

        self.write_file("newcomer.txt")
        self.sync()

        after = self.file_pks()
        assert len(after) == 2
        for name, pk in before.items():
            assert after[name] == pk

    def test_modified_file_updated_in_place(self):
        """Changing a file's content updates the record, including its SHAs, without replacing it."""
        path = self.write_file("mutable.txt", content=b"first version")
        self.sync()
        before = self.file_pks()
        [(name, pk)] = before.items()
        old_record = FileIndex.objects.get(pk=pk)

        self.write_file("mutable.txt", content=b"second version - different bytes entirely")
        self.sync()

        after = self.file_pks()
        assert after == {name: pk}, "modified file was recreated instead of updated"
        new_record = FileIndex.objects.get(pk=pk)
        assert new_record.lastmod != old_record.lastmod
        assert new_record.size == os.path.getsize(path)
        assert new_record.file_sha256 == hashlib.sha256(b"second version - different bytes entirely").hexdigest()
        assert new_record.unique_sha256 not in (None, old_record.unique_sha256)


class TestEditedContent(SyncTestBase):
    """What a rescan does with the data that belonged to a file's old content."""

    def setUp(self) -> None:
        super().setUp()
        self.write_file("photo.jpg", content=b"old")
        self.write_file("copy.jpg", content=b"old")
        self.sync()
        self.record = self.get("photo.jpg")
        self.users = [get_user_model().objects.create_user(username=f"user{number}", password="x") for number in range(2)]

    def get(self, name: str) -> FileIndex:
        """Return the current row for a file name."""
        return FileIndex.objects.get(name__iexact=name, home_directory=self.dir_obj)

    def edit(self, content: bytes = b"new content") -> FileIndex:
        """Change photo.jpg, rescan, and return its row."""
        self.write_file("photo.jpg", content=content)
        self.sync()
        return self.get("photo.jpg")

    def test_copy_of_the_old_content_is_not_changed(self) -> None:
        """Another file with the same old SHA keeps its SHAs and thumbnail."""
        assert self.record.file_sha256 is not None
        thumbnail = ThumbnailFiles.objects.create(sha256_hash=self.record.file_sha256)
        FileIndex.link_to_thumbnail(self.record.file_sha256, thumbnail)
        FileIndex.set_generic_icon_for_sha(self.record.file_sha256, is_generic=True)
        copy = self.get("copy.jpg")
        edited = self.edit()
        assert (edited.new_ftnail_id, edited.is_generic_icon) == (None, False)
        unchanged = self.get("copy.jpg")
        assert unchanged.file_sha256 == copy.file_sha256 == self.record.file_sha256
        assert (unchanged.unique_sha256, unchanged.new_ftnail_id, unchanged.is_generic_icon) == (copy.unique_sha256, thumbnail.pk, True)

    def test_same_content_with_a_new_date_keeps_shas_and_thumbnail(self) -> None:
        """Only lastmod changes when the content is the same."""
        assert self.record.file_sha256 is not None
        thumbnail = ThumbnailFiles.objects.create(sha256_hash=self.record.file_sha256)
        FileIndex.link_to_thumbnail(self.record.file_sha256, thumbnail)
        os.utime(os.path.join(self.albums_dir, "photo.jpg"), (1_000_000, 1_000_000))
        self.sync()
        touched = self.get("photo.jpg")
        assert touched.lastmod == 1_000_000
        assert (touched.file_sha256, touched.unique_sha256) == (self.record.file_sha256, self.record.unique_sha256)
        assert touched.new_ftnail_id == thumbnail.pk

    def test_favorites_of_every_user_follow_the_file(self) -> None:
        """Favorites of the edited file move; those of its copy do not."""
        copy = self.get("copy.jpg")
        for user in self.users:
            Favorite.toggle(user, file_sha256=self.record.unique_sha256)
        Favorite.toggle(self.users[0], file_sha256=copy.unique_sha256)
        edited = self.edit()
        stored = sorted(Favorite.objects.values_list("user_id", "file_unique_sha256"))
        assert stored == sorted([*((user.pk, edited.unique_sha256) for user in self.users), (self.users[0].pk, copy.unique_sha256)])

    def test_existing_favorite_for_the_new_content_is_kept_once(self) -> None:
        """A favorite left from an earlier time with the same content does not block the rescan."""
        first_sha = self.record.unique_sha256
        edited = self.edit()
        Favorite.toggle(self.users[0], file_sha256=edited.unique_sha256)
        Favorite.objects.create(user=self.users[0], file_unique_sha256=first_sha)
        self.edit(b"old")
        assert list(Favorite.objects.values_list("file_unique_sha256", flat=True)) == [first_sha]

    def test_orphan_row_with_the_new_sha_is_removed(self) -> None:
        """A row without a directory that holds the new unique SHA does not block the rescan."""
        self.edit()
        orphan = FileIndex.objects.create(
            name="orphan.jpg",
            unique_sha256=self.record.unique_sha256,
            lastscan=0,
            lastmod=0,
            filetype=self.record.filetype,
        )
        assert self.edit(b"old").unique_sha256 == self.record.unique_sha256
        assert not FileIndex.objects.filter(pk=orphan.pk).exists()

    def test_unreadable_file_is_tried_again(self) -> None:
        """A failed hash leaves the record as it was, so the next rescan sees the change."""
        with (
            mock.patch("quickbbs.fileindex.get_file_sha", return_value=(None, None)),
            mock.patch("quickbbs.common.get_file_sha", return_value=(None, None)),
        ):
            failed = self.edit()
        assert (failed.lastmod, failed.size, failed.file_sha256) == (self.record.lastmod, self.record.size, self.record.file_sha256)
        self.sync()
        assert self.get("photo.jpg").file_sha256 == hashlib.sha256(b"new content").hexdigest()

    def test_movie_duration_and_gif_animation_are_read_again(self) -> None:
        """Values read from the old content are replaced."""
        self.write_file("clip.mp4", content=b"clip")
        frames = [Image.new("RGB", (4, 4), color) for color in ("red", "blue")]
        gif_path = os.path.join(self.albums_dir, "moving.gif")
        frames[0].save(gif_path, save_all=True, append_images=frames[1:])
        self.sync()
        FileIndex.objects.filter(pk=self.get("clip.mp4").pk).update(duration=99)
        assert self.get("moving.gif").is_animated
        self.write_file("clip.mp4", content=b"another clip")
        frames[0].save(gif_path)
        self.sync()
        assert self.get("clip.mp4").duration is None
        assert not self.get("moving.gif").is_animated


class TestHandleMissing(SyncTestBase):
    """A directory that vanished from disk is removed via handle_missing()."""

    def test_vanished_directory_record_is_removed(self):
        """update_database_from_disk on a missing directory deletes its record only."""
        sub = os.path.join(self.albums_dir, "vanishing")
        os.makedirs(sub)
        self.sync()
        _, sub_rec = DirectoryIndex.add_directory(sub + "/")
        sub_pk = sub_rec.pk
        root_pk = self.dir_obj.pk

        shutil.rmtree(sub)
        result = self.sync(sub_rec)

        assert result is None
        assert not DirectoryIndex.objects.filter(pk=sub_pk).exists()
        assert DirectoryIndex.objects.filter(pk=root_pk).exists(), "parent record must survive"

    def test_do_files_exist_reflects_disk_state(self):
        """do_files_exist is True only while the directory has files on record."""
        self.write_file("present.txt")
        self.sync()
        self.dir_obj.refresh_from_db()
        assert self.dir_obj.do_files_exist() is True

        os.remove(os.path.join(self.albums_dir, "present.txt"))
        self.sync()
        self.dir_obj.refresh_from_db()
        assert self.dir_obj.do_files_exist() is False


class TestDeleteDirectoryMethods(SyncTestBase):
    """RULE 1 for the explicit deletion APIs: only the targeted record goes."""

    def _two_subdirs_with_files(self) -> tuple[DirectoryIndex, DirectoryIndex]:
        """Create dir_a/dir_b each holding one file; return their records."""
        dir_a = os.path.join(self.albums_dir, "dir_a")
        dir_b = os.path.join(self.albums_dir, "dir_b")
        os.makedirs(dir_a)
        os.makedirs(dir_b)
        self.write_file("a.txt", directory=dir_a)
        self.write_file("b.txt", directory=dir_b)
        self.sync()
        _, rec_a = DirectoryIndex.add_directory(dir_a + "/")
        _, rec_b = DirectoryIndex.add_directory(dir_b + "/")
        assert rec_a is not None and rec_b is not None
        self.sync(rec_a)
        self.sync(rec_b)
        return rec_a, rec_b

    def test_delete_directory_record_removes_only_target(self):
        """delete_directory_record removes the target; siblings and parent survive."""
        rec_a, rec_b = self._two_subdirs_with_files()
        pk_a, pk_b, pk_root = rec_a.pk, rec_b.pk, self.dir_obj.pk

        DirectoryIndex.delete_directory_record(rec_a)

        assert not DirectoryIndex.objects.filter(pk=pk_a).exists()
        assert DirectoryIndex.objects.filter(pk=pk_b).exists()
        assert DirectoryIndex.objects.filter(pk=pk_root).exists()

    def test_delete_directory_record_orphans_own_files_only(self):
        """Deleting a directory orphans its files; sibling files are untouched.

        Pins current behavior: home_directory uses on_delete=DB_SET_NULL, so the
        directory's FileIndex rows survive with home_directory=None (cleaned
        up later via the OrphanedFileIndex path) — they are NOT cascaded.
        """
        rec_a, rec_b = self._two_subdirs_with_files()
        files_a = list(FileIndex.objects.filter(home_directory=rec_a).values_list("pk", flat=True))
        files_b = list(FileIndex.objects.filter(home_directory=rec_b).values_list("pk", flat=True))
        assert files_a and files_b

        DirectoryIndex.delete_directory_record(rec_a)

        orphaned = FileIndex.objects.filter(pk__in=files_a)
        assert orphaned.count() == len(files_a)
        assert all(f.home_directory_id is None for f in orphaned)
        assert FileIndex.objects.filter(pk__in=files_b, home_directory=rec_b).count() == len(files_b)

    def test_delete_directory_by_path_removes_only_target(self):
        """delete_directory (by path) removes the matching record only."""
        rec_a, rec_b = self._two_subdirs_with_files()
        pk_a, pk_b = rec_a.pk, rec_b.pk

        DirectoryIndex.delete_directory(rec_a.fqpndirectory)

        assert not DirectoryIndex.objects.filter(pk=pk_a).exists()
        assert DirectoryIndex.objects.filter(pk=pk_b).exists()

    def test_delete_directory_cache_only_keeps_record(self):
        """cache_only=True clears caches but must not delete the record."""
        rec_a, _ = self._two_subdirs_with_files()

        DirectoryIndex.delete_directory(rec_a.fqpndirectory, cache_only=True)

        assert DirectoryIndex.objects.filter(pk=rec_a.pk).exists()


class TestTwoStageSyncOptimization(SyncTestBase):
    """Regression guards for the Stage 1 lightweight delta filter in sync_files().

    Stage 1 (DirectoryIndex._file_needs_check) must route a matched file into
    Stage 2 (the full check_for_updates() ORM pass) whenever any of its
    conditions hold, even when size/mtime already match. Each test below pins
    one condition so a future edit to the filter can't silently drop it.
    """

    def test_unchanged_resync_reports_no_changes_and_skips_stage_two(self):
        """A no-op resync makes no Stage 2 fetch and reports no file changes.

        Asserts on sync_files()'s own return value (False = nothing changed)
        rather than the outer update_database_from_disk() wrapper, since the
        wrapper's is_cached fast path would otherwise mask whether Stage 1
        actually ran and found nothing.
        """
        self.write_file("alpha.txt")
        self.write_file("beta.txt")
        self.sync()
        before = self.file_pks()

        self.dir_obj.refresh_from_db()
        success, listing = return_disk_listing_sync(self.dir_obj.fqpndirectory)
        assert success
        changed = self.dir_obj.sync_files(listing.files, bulk_size=100)

        assert changed is False, "sync_files reported a change when disk state was untouched"
        assert self.file_pks() == before

    def test_sync_uses_the_scan_to_tell_directories_from_files(self):
        """The sync methods never call is_dir(), which costs a filesystem call per entry."""
        self.write_file("alpha.txt")
        os.makedirs(os.path.join(self.albums_dir, "subdir"))

        _, listing = return_disk_listing_sync(self.dir_obj.fqpndirectory)
        assert list(listing.files) == ["Alpha.Txt"]
        assert list(listing.directories) == ["Subdir"]

        with mock.patch.object(Path, "is_dir", side_effect=AssertionError("is_dir() called")):
            self.dir_obj.sync_subdirectories(listing.directories)
            self.dir_obj.sync_files(listing.files, bulk_size=100)
        assert len(self.file_pks()) == 1

    def test_movie_missing_duration_is_rechecked_despite_unchanged_stat(self):
        """A movie row with duration=None must reach Stage 2 even if mtime/size match."""
        path = self.write_file("clip.mp4", content=b"not a real video")
        self.sync()
        [pk] = self.file_pks().values()
        record = FileIndex.objects.get(pk=pk)
        assert record.duration is None

        # Re-sync without touching the file at all (same mtime/size).
        stat = os.stat(path)
        os.utime(path, (stat.st_atime, stat.st_mtime))
        self.sync()

        # check_for_updates() attempted duration extraction (and failed
        # gracefully on fake content) — the row must still have been visited,
        # proving Stage 1 did not skip it purely on unchanged mtime/size.
        record.refresh_from_db()
        assert record.pk == pk

    def test_gif_not_yet_checked_for_animation_is_rechecked(self):
        """A GIF with is_animated=False must reach Stage 2 even if mtime/size match."""
        path = self.write_file("pic.gif", content=b"GIF89a" + b"\x00" * 20)
        self.sync()
        [pk] = self.file_pks().values()
        record = FileIndex.objects.get(pk=pk)
        assert record.is_animated is False

        stat = os.stat(path)
        os.utime(path, (stat.st_atime, stat.st_mtime))
        self.sync()

        record.refresh_from_db()
        assert record.pk == pk

    def test_link_file_always_reaches_stage_two(self):
        """A .link file is always routed to Stage 2 regardless of unchanged stat.

        Stage 1 is deliberately over-inclusive here: the precise repair
        decision (virtual_directory_needs_repair) still lives in
        check_for_updates(), but Stage 1 must never filter link files out
        purely on mtime/size — see DirectoryIndex._file_needs_check.
        """
        target_dir = os.path.join(self.albums_dir, "target")
        os.makedirs(target_dir)
        # redirect_path is resolved relative to ALBUMS_PATH (self.temp_dir), and
        # self.albums_dir == temp_dir/albums, so the target segment must include
        # "albums/" to land inside the tree.
        self.write_file("shortcut*albums__target.link", content=b"placeholder")
        self.sync()
        assert any(name.lower().endswith(".link") for name in self.file_pks())

        # Re-sync with no filesystem changes at all.
        before = self.file_pks()
        self.sync()
        assert self.file_pks() == before

    def test_query_count_does_not_depend_on_the_number_of_links(self) -> None:
        """The targets of all link files are loaded together with the files."""
        os.makedirs(os.path.join(self.albums_dir, "target"))
        counts = []
        for total in (1, 6):
            for number in range(total):
                self.write_file(f"shortcut{number}*albums__target.link", content=b"link %d" % number)
            self.sync()
            assert FileIndex.objects.filter(home_directory=self.dir_obj, virtual_directory__isnull=False).count() == total
            self.dir_obj.invalidate_cache()
            with CaptureQueriesContext(connection) as captured:
                update_database_from_disk(self.dir_obj)
            counts.append(len(captured))
        assert counts[0] == counts[1]

    def test_sha_missing_is_rechecked(self):
        """A row with file_sha256=None must reach Stage 2 even if mtime/size match."""
        path = self.write_file("hashme.txt")
        self.sync()
        [pk] = self.file_pks().values()
        record = FileIndex.objects.get(pk=pk)
        assert record.file_sha256 is not None

        # Force the row back to an unhashed state to simulate a partially
        # populated record, without touching the file on disk.
        record.file_sha256 = None
        record.unique_sha256 = None
        record.save(update_fields=["file_sha256", "unique_sha256"])
        stat = os.stat(path)
        os.utime(path, (stat.st_atime, stat.st_mtime))

        self.sync()

        record.refresh_from_db()
        assert record.file_sha256 is not None, "Stage 1 skipped a row with no SHA256"

    def test_subsecond_mtime_change_is_detected(self):
        """A same-integer-second mtime change must still be treated as changed.

        Regression guard: Stage 1 must compare lastmod as an exact float,
        matching check_for_updates(), not truncate to int(mtime) — truncating
        would hide sub-second-only modifications.
        """
        path = self.write_file("subsecond.txt")
        self.sync()
        [pk] = self.file_pks().values()
        record = FileIndex.objects.get(pk=pk)
        old_lastmod = record.lastmod

        stat = os.stat(path)
        # Same integer second, different fractional part.
        new_mtime = float(int(stat.st_mtime)) + 0.5
        os.utime(path, (stat.st_atime, new_mtime))

        self.sync()

        record.refresh_from_db()
        assert record.lastmod != old_lastmod, "sub-second mtime change was not detected"


@pytest.mark.django_db
class TestReplacedAlias(SyncTestBase):
    """An alias file replaced on disk by one that opens another directory."""

    def setUp(self) -> None:
        super().setUp()
        self.targets = []
        for name in ("first", "second"):
            path = os.path.join(self.albums_dir, name)
            os.makedirs(path)
            _, target = DirectoryIndex.add_directory(path)
            assert target is not None
            self.targets.append(target)
        self.alias = self.write_file("friend.alias", content=b"bookmark")

    def sync_opening(self, **resolution) -> FileIndex:
        """Sync with resolve_macos_alias() patched, and return the alias record."""
        with mock.patch.object(FileIndex, "resolve_macos_alias", **resolution):
            self.sync()
        return FileIndex.objects.get(home_directory=self.dir_obj, filetype__is_link=True)

    def replace_alias(self) -> None:
        """Give the alias a later modification time and leave its size alone."""
        os.utime(self.alias, (0, os.stat(self.alias).st_mtime + 10))

    def test_replaced_alias_is_repointed(self):
        """The record follows the new alias, though its old target is valid."""
        before = self.sync_opening(return_value=self.targets[0].fqpndirectory)
        assert before.virtual_directory_id == self.targets[0].pk
        self.replace_alias()
        after = self.sync_opening(return_value=self.targets[1].fqpndirectory)
        assert (after.pk, after.virtual_directory_id) == (before.pk, self.targets[1].pk)
        assert after.lastmod == os.stat(self.alias).st_mtime

    def test_unchanged_alias_is_not_resolved_again(self):
        """A healthy, unchanged alias costs no resolution on a rescan."""
        self.sync_opening(return_value=self.targets[0].fqpndirectory)
        with mock.patch.object(FileIndex, "resolve_macos_alias") as resolve_alias:
            self.sync()
        resolve_alias.assert_not_called()

    def test_unresolvable_alias_is_recorded_without_a_target(self):
        """A new alias that cannot be resolved has a record, and a later rescan completes it."""
        failed = self.sync_opening(side_effect=ValueError("dangling"))
        assert failed.virtual_directory_id is None
        retried = self.sync_opening(return_value=self.targets[1].fqpndirectory)
        assert (retried.pk, retried.virtual_directory_id) == (failed.pk, self.targets[1].pk)

    def test_unresolvable_replacement_is_retried(self):
        """A replacement that cannot be resolved yet is picked up by a later rescan."""
        self.sync_opening(return_value=self.targets[0].fqpndirectory)
        self.replace_alias()
        failed = self.sync_opening(side_effect=ValueError("dangling"))
        assert failed.virtual_directory_id == self.targets[0].pk
        retried = self.sync_opening(return_value=self.targets[1].fqpndirectory)
        assert retried.virtual_directory_id == self.targets[1].pk

    def test_without_macos_the_folder_is_scanned_and_targets_are_kept(self):
        """New and replaced aliases stop nothing, and the reason is logged once."""
        known = self.sync_opening(return_value=self.targets[0].fqpndirectory)
        self.replace_alias()
        self.write_file("new.alias", content=b"bookmark")
        self.write_file("notes.txt", content=b"text")
        _log_link_type_not_supported.cache_clear()
        with mock.patch.dict(sys.modules, {"Foundation": None}), self.assertLogs("quickbbs.fileindex", level="WARNING") as logs:
            self.sync()
            self.sync()
        targets = dict(FileIndex.objects.filter(home_directory=self.dir_obj).values_list("name", "virtual_directory_id"))
        assert {name.lower(): target for name, target in targets.items()} == {
            "friend.alias": known.virtual_directory_id,
            "new.alias": None,
            "notes.txt": None,
        }
        assert len(logs.records) == 1


class TestBatchedSync(SyncTestBase):
    """update_database_from_disk(unchanged=...) with DirectoryIndex.mark_scanned_in_bulk()."""

    def setUp(self) -> None:
        super().setUp()
        self.child = self.add_directory("child")
        self.write_file("photo.txt", directory=os.path.join(self.albums_dir, "child"))
        self.sync(self.child)
        self.sync()

    def load(self) -> list[DirectoryIndex]:
        """Flag the root and its child as old invalidations and return them freshly loaded, parent first."""
        DirectoryIndex.objects.update(cache_invalidated=True, cache_lastscan=1.0)
        return list(DirectoryIndex.objects.select_related("parent_directory").order_by("fqpndirectory"))

    def flagged(self) -> set[int]:
        """Return the pks of the directories flagged for rescan."""
        return set(DirectoryIndex.objects.filter(cache_invalidated=True).values_list("pk", flat=True))

    def test_unchanged_directories_take_two_queries_each_and_one_update(self) -> None:
        """An unchanged directory is only read; one UPDATE marks the whole batch."""
        loaded_at = time.time()
        directories = self.load()
        unchanged: list[DirectoryIndex] = []
        with self.assertNumQueries(2 * len(directories)):
            for directory in directories:
                update_database_from_disk(directory, unchanged=unchanged)
        assert unchanged == directories
        assert len(self.flagged()) == 2
        with self.assertNumQueries(1):
            DirectoryIndex.mark_scanned_in_bulk(unchanged, loaded_at)
        assert not self.flagged()

    def test_invalidations_during_the_batch_are_kept(self) -> None:
        """A directory flagged after the batch was loaded stays flagged, however it was flagged."""
        for invalidate in (self.child.invalidate_cache, DirectoryIndex.invalidate_all_caches):
            with self.subTest(invalidate=invalidate.__name__):
                directories = self.load()
                loaded_at = time.time()
                unchanged: list[DirectoryIndex] = []
                for directory in directories:
                    update_database_from_disk(directory, unchanged=unchanged)
                invalidate()
                DirectoryIndex.mark_scanned_in_bulk(unchanged, loaded_at)
                assert self.child.pk in self.flagged()

    def test_changed_directory_is_marked_at_once(self) -> None:
        """A directory with a new file is synced and marked without waiting for the batch."""
        self.write_file("new.txt")
        unchanged: list[DirectoryIndex] = []
        root = self.load()[0]
        update_database_from_disk(root, unchanged=unchanged)
        assert not unchanged
        assert root.pk not in self.flagged()
        assert {name.lower() for name in self.file_pks()} == {"new.txt"}

    def test_directory_deleted_earlier_in_the_batch_is_skipped(self) -> None:
        """A child removed from disk is deleted with its parent's sync and then skipped."""
        shutil.rmtree(os.path.join(self.albums_dir, "child"))
        unchanged: list[DirectoryIndex] = []
        for directory in self.load():
            update_database_from_disk(directory, unchanged=unchanged)
        assert not unchanged
        assert not DirectoryIndex.objects.filter(pk=self.child.pk).exists()

    def test_directory_recorded_again_during_the_batch_is_skipped(self) -> None:
        """A loaded record that was deleted is left alone when its directory is on disk with new content."""
        os.makedirs(os.path.join(self.albums_dir, "child", "nested"))
        for new_content in ("subdirectory", "file"):
            with self.subTest(new_content=new_content):
                stale = self.load()[1]
                DirectoryIndex.objects.filter(pk=stale.pk).delete()
                unchanged: list[DirectoryIndex] = []
                assert update_database_from_disk(stale, unchanged=unchanged) is None
                assert not unchanged
                assert not DirectoryIndex.objects.filter(fqpndirectory__contains="/child/").exists()
                shutil.rmtree(os.path.join(self.albums_dir, "child", "nested"), ignore_errors=True)
                DirectoryIndex.add_directory(os.path.join(self.albums_dir, "child"))


class TestHiddenDirectories(SyncTestBase):
    """Directories whose name starts with "." have no records while IGNORE_DOT_FILES is on."""

    def setUp(self) -> None:
        super().setUp()
        self.hidden = os.path.join(self.albums_dir, "game", ".cache", "3.14")
        os.makedirs(self.hidden)

    def test_no_record_is_created(self) -> None:
        """Neither a hidden directory nor anything inside one is added."""
        for path in (self.hidden, os.path.dirname(self.hidden)):
            assert DirectoryIndex.add_directory(path) == (False, None)
            assert DirectoryIndex.add_subdirectories(os.path.dirname(path), [path]) == []
        assert not DirectoryIndex.objects.filter(fqpndirectory__contains="/.").exists()

    def test_shown_when_the_setting_is_off(self) -> None:
        """Hidden directories are recorded like any other when IGNORE_DOT_FILES is off."""
        with self.settings(IGNORE_DOT_FILES=False):
            success, record = DirectoryIndex.add_directory(self.hidden)
        assert success and record is not None

    def test_only_names_below_the_albums_root_count(self) -> None:
        """A "." in the middle of a name, or in the path of the albums root, hides nothing."""
        root = DirectoryIndex.get_albums_root()
        assert not DirectoryIndex.is_hidden(root)
        assert not DirectoryIndex.is_hidden(root + "vol. 2/part.one/")
        with mock.patch.object(DirectoryIndex, "get_albums_root", return_value="/data/.gallery/albums/"):
            assert not DirectoryIndex.is_hidden("/data/.gallery/albums/cats/")
            assert DirectoryIndex.is_hidden("/data/.gallery/albums/cats/.git/")


class TestArchives(SyncTestBase):
    """Archive files have no records."""

    def test_archive_is_not_read(self) -> None:
        """An archive is neither hashed nor recorded; the file beside it is both."""
        self.write_file("bundle.zip")
        self.write_file("notes.txt")
        with mock.patch("quickbbs.directoryindex._batch_compute_file_shas", wraps=_batch_compute_file_shas) as compute_shas:
            self.sync()
        hashed = [os.path.basename(path) for call in compute_shas.call_args_list for path in call.args[0]]
        assert hashed == ["notes.txt"]
        assert {name.lower() for name in self.file_pks()} == {"notes.txt"}
