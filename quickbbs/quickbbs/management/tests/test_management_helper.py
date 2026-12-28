"""Tests for quickbbs/management/commands/management_helper.py — pure DB helpers."""

from __future__ import annotations

import os
import shutil
import tempfile

import pytest

from filetypes.models import filetypes
from quickbbs.management.commands.management_helper import (
    invalidate_directories_with_null_sha256,
    invalidate_empty_directories,
    repair_links,
)
from quickbbs.models import DirectoryIndex, FileIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase

pytestmark = pytest.mark.api


def _get_ft(fileext: str) -> filetypes:
    """Return filetypes object for a given extension."""
    return filetypes.objects.get(fileext=fileext)


def _sha(prefix: str) -> str:
    """Return a 64-char hex-like string padded with zeros."""
    return (prefix + "0" * 64)[:64]


def _make_fileindex(directory: DirectoryIndex, name: str, ft: filetypes, **kwargs) -> FileIndex:
    """Create a minimal FileIndex record without touching the filesystem."""
    defaults = {
        "home_directory": directory,
        "name": name,
        "lastscan": 0.0,
        "lastmod": 0.0,
        "filetype": ft,
        "delete_pending": False,
        "is_generic_icon": False,
    }
    defaults.update(kwargs)
    return FileIndex.objects.create(**defaults)


class ManagementHelperTestBase(AlbumsRootTestCase):
    """Common tempdir/ALBUMS_PATH setup for management_helper tests."""

    def setUp(self) -> None:
        super().setUp()
        self.dir_with_files = self.add_directory()
        self.empty_dir = self.add_directory("empty")
        self.ft_txt = _get_ft(".txt")
        self.ft_link = _get_ft(".link")


class TestInvalidateEmptyDirectories(ManagementHelperTestBase):
    """Tests for invalidate_empty_directories."""

    def test_no_empty_directories_returns_zero(self):
        """When no directory has zero files, nothing is invalidated."""
        _make_fileindex(self.dir_with_files, "a.txt", self.ft_txt, file_sha256=_sha("a"), unique_sha256=_sha("ua"))
        self.empty_dir.delete()
        count = invalidate_empty_directories(verbose=False)
        assert count == 0

    def test_empty_directory_invalidated(self):
        """A directory with zero FileIndex entries is marked cache_invalidated."""
        self.empty_dir.cache_invalidated = False
        self.empty_dir.save(update_fields=["cache_invalidated"])
        count = invalidate_empty_directories(verbose=False)
        assert count >= 1
        self.empty_dir.refresh_from_db()
        assert self.empty_dir.cache_invalidated is True

    def test_start_path_filters_scope(self):
        """start_path restricts invalidation to directories under that prefix."""
        unrelated_root = tempfile.mkdtemp()
        try:
            count = invalidate_empty_directories(start_path=unrelated_root, verbose=False)
            assert count == 0
        finally:
            shutil.rmtree(unrelated_root, ignore_errors=True)


class TestInvalidateDirectoriesWithNullSha256(ManagementHelperTestBase):
    """Tests for invalidate_directories_with_null_sha256."""

    def test_no_null_sha_files_returns_zero(self):
        """When all files have a SHA256, nothing is invalidated."""
        _make_fileindex(self.dir_with_files, "a.txt", self.ft_txt, file_sha256=_sha("a"), unique_sha256=_sha("ua"))
        count = invalidate_directories_with_null_sha256(verbose=False)
        assert count == 0

    def test_null_sha_file_invalidates_parent_directory(self):
        """A file with NULL file_sha256 causes its parent directory to be invalidated."""
        _make_fileindex(self.dir_with_files, "broken.txt", self.ft_txt, file_sha256=None, unique_sha256=_sha("ub"))
        count = invalidate_directories_with_null_sha256(verbose=False)
        assert count == 1


class TestRepairLinks(ManagementHelperTestBase):
    """Tests for repair_links()."""

    def make_link(self, home: DirectoryIndex, name: str, target: DirectoryIndex | None = None) -> FileIndex:
        """Create a .link file on disk with a record that points at target."""
        with open(os.path.join(home.fqpndirectory, name), "wb"):
            pass
        return _make_fileindex(home, name, self.ft_link, file_sha256=_sha("c"), unique_sha256=_sha(f"u{home.pk}"), virtual_directory=target)

    def test_broken_link_is_repaired_once_its_target_exists(self):
        """A link with no target stays broken until the target is on disk, then points at it."""
        home = self.add_directory("home")
        link = self.make_link(home, "go*albums__later.link")
        assert len(repair_links().broken) == 1

        os.makedirs(os.path.join(self.albums_dir, "later"))
        assert len(repair_links(dry_run=True).repointed) == 1
        link.refresh_from_db()
        assert link.virtual_directory is None

        assert len(repair_links().repointed) == 1
        link.refresh_from_db()
        assert link.virtual_directory is not None and link.virtual_directory.name == "later"
        assert not repair_links().repointed

    def test_wrong_target_is_corrected(self):
        """A link recorded with another directory is pointed at the one it names."""
        home, right, wrong = (self.add_directory(name) for name in ("home", "right", "wrong"))
        link = self.make_link(home, "go*albums__right.link", target=wrong)
        repair_links()
        link.refresh_from_db()
        assert link.virtual_directory_id == right.pk

    def test_target_removed_from_disk_is_broken(self):
        """A record for the target does not make the link valid when the directory is gone."""
        home, target = self.add_directory("home"), self.add_directory("target")
        self.make_link(home, "go*albums__target.link", target=target)
        assert not repair_links().broken
        os.rmdir(target.fqpndirectory)
        assert len(repair_links().broken) == 1

    def test_unresolvable_link_keeps_a_target_that_exists(self):
        """A link that no longer resolves keeps its recorded gallery directory."""
        home, target = self.add_directory("home"), self.add_directory("target")
        link = self.make_link(home, "go*albums__gone.link", target=target)
        result = repair_links()
        assert (len(result.kept), result.broken) == (1, [])
        link.refresh_from_db()
        assert link.virtual_directory_id == target.pk

    def test_start_path_and_missing_files(self):
        """Only links under start_path are checked; one missing from disk is reported."""
        inside, outside = self.add_directory("inside"), self.add_directory("outside")
        for home in (inside, outside):
            self.make_link(home, "go*albums__inside.link")
        os.remove(os.path.join(inside.fqpndirectory, "go*albums__inside.link"))
        result = repair_links(start_path=inside.fqpndirectory)
        assert (result.checked, len(result.missing_files), result.repointed) == (1, 1, [])
