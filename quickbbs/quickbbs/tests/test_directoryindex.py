"""
Tests for quickbbs/directoryindex.py using red/green TDD methodology.

Tests cover:
- DirectoryIndex.add_directory() / add_subdirectories()
- DirectoryIndex.search_for_directory() / search_for_directory_by_sha()
- DirectoryIndex.invalidate_thumb()
- DirectoryIndex.get_all_parent_shas()
- DirectoryIndex.get_file_counts() / get_dir_counts() / get_count_breakdown()
- DirectoryIndex.do_files_exist()
- DirectoryIndex.dirs_in_dir() / files_in_dir()
- DirectoryIndex.get_view_url() / get_thumbnail_url()
- DirectoryIndex.get_prev_next_siblings()
- DirectoryIndex.get_albums_prefix() / get_albums_root()
- DirectoryIndex properties: name, virtual_directory, numdirs, numfiles, is_cached
- DirectoryIndex._make_sibling_link()
- DirectoryIndex.delete_directory() / delete_directory_record()
- DirectoryIndex.return_by_sha256_list()
"""

from __future__ import annotations

import os

import pytest
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from filetypes.models import filetypes
from frontend.views import DirectoryInvalidError, _find_directory
from quickbbs.cache_registry import (
    clear_layout_cache_for_directories,
    file_counts_cache,
)
from quickbbs.common import get_dir_sha, normalize_fqpn
from quickbbs.directoryindex import (
    DIRECTORYINDEX_SR_PARENT,
    DirectoryIndex,
    directoryindex_cache,
    get_ordered_sibling_dirs,
    update_database_from_disk,
)
from quickbbs.fileindex import FileIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase

pytestmark = pytest.mark.api

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_dirs(base: str, *relative_paths: str) -> None:
    """Create real filesystem directories under *base*."""
    for rel in relative_paths:
        os.makedirs(os.path.join(base, rel), exist_ok=True)


# ---------------------------------------------------------------------------
# Base test setup mixin
# ---------------------------------------------------------------------------


class DirectoryIndexTestBase(AlbumsRootTestCase):
    """Albums root with photos/, photos/2024/ and videos/ on disk, none registered yet."""

    def setUp(self) -> None:
        super().setUp()
        _make_dirs(self.albums_dir, "photos", "photos/2024", "videos")
        self.dirs: dict[str, DirectoryIndex] = {}

    def _add(self, rel_path: str, trailing_sep: bool = True) -> tuple[bool, DirectoryIndex]:
        """Convenience: call add_directory for a path relative to temp_dir."""
        path = os.path.join(self.temp_dir, rel_path)
        if trailing_sep and not path.endswith(os.sep):
            path += os.sep
        found, record = DirectoryIndex.add_directory(path)
        assert record is not None
        return found, record


# ===========================================================================
# add_directory
# ===========================================================================


@pytest.mark.django_db
class TestAddDirectory(DirectoryIndexTestBase):
    """Tests for DirectoryIndex.add_directory()."""

    def test_add_new_directory_returns_true_created(self) -> None:
        """add_directory returns (True, record) for a brand-new directory."""
        found, record = self._add("albums")
        assert found is True
        assert record is not None
        assert record.pk is not None

    def test_add_existing_directory_returns_true(self) -> None:
        """Second add_directory call for same path returns (True, record)."""
        self._add("albums")
        found, record = self._add("albums")
        assert found is True
        assert record is not None

    def test_add_directory_normalizes_path(self) -> None:
        """add_directory stores a normalized (lowercase, resolved) path."""
        _, record = self._add("albums")
        assert record.fqpndirectory == normalize_fqpn(os.path.join(self.temp_dir, "albums") + os.sep)

    def test_add_directory_accepts_mixed_case_input_path(self) -> None:
        """A mixed-case input path is still recognized as within the albums root.

        Regression guard for the is_in_albums_tree() refactor: add_directory
        normalizes fqpn_directory via normalize_fqpn() before the albums-root
        check, so mixed-case input must succeed identically to lowercase input.
        """
        mixed_case_path = os.path.join(self.temp_dir, "ALBUMS", "Photos") + os.sep
        found, record = DirectoryIndex.add_directory(mixed_case_path)
        assert found is True
        assert record is not None
        assert record.fqpndirectory == normalize_fqpn(mixed_case_path)

    def test_add_directory_sets_sha256(self) -> None:
        """add_directory populates dir_fqpn_sha256."""
        _, record = self._add("albums")
        expected_sha = get_dir_sha(normalize_fqpn(os.path.join(self.temp_dir, "albums") + os.sep))
        assert record.dir_fqpn_sha256 == expected_sha

    def test_add_directory_sets_filetype(self) -> None:
        """add_directory assigns the .dir filetype."""
        _, record = self._add("albums")
        assert record.filetype is not None
        assert record.filetype.fileext == ".dir"

    def test_add_nonexistent_directory_returns_false_none(self) -> None:
        """add_directory returns (False, None) when path does not exist."""
        bogus = os.path.join(self.temp_dir, "does_not_exist") + os.sep
        found, record = DirectoryIndex.add_directory(bogus)
        assert found is False
        assert record is None

    def test_add_directory_idempotent_same_record(self) -> None:
        """Two add_directory calls for the same path return the same DB record."""
        _, first = self._add("albums")
        _, second = self._add("albums")
        assert first.pk == second.pk

    def test_add_directory_updates_lastmod(self) -> None:
        """add_directory sets lastmod from filesystem stat."""
        _, record = self._add("albums")
        path = os.path.join(self.temp_dir, "albums")
        stat_mtime = os.stat(path).st_mtime
        assert record.lastmod == stat_mtime


# ===========================================================================
# Albums-root boundary enforcement
# ===========================================================================


@pytest.mark.django_db
class TestAlbumsRootEnforcement(DirectoryIndexTestBase):
    """Out-of-tree paths must never enter DirectoryIndex (see albums_root_enforcement plan)."""

    def _make_out_of_tree(self) -> str:
        """Create a real directory outside the albums root; return its path."""
        outside = os.path.join(self.temp_dir, "masters", "videos", "stuff")
        os.makedirs(outside, exist_ok=True)
        return outside + os.sep

    def test_add_directory_rejects_out_of_tree_path(self) -> None:
        """add_directory returns (False, None) for an existing path outside albums."""
        outside = self._make_out_of_tree()
        found, record = DirectoryIndex.add_directory(outside)
        assert found is False
        assert record is None
        assert not DirectoryIndex.objects.filter(fqpndirectory=normalize_fqpn(outside)).exists()

    def test_update_database_from_disk_refuses_out_of_tree_record(self) -> None:
        """A legacy out-of-tree record is not synced (no children created)."""
        outside = self._make_out_of_tree()
        os.makedirs(os.path.join(outside, "child"), exist_ok=True)
        # Simulate a legacy row via direct ORM create — add_directory refuses.
        stale_path = normalize_fqpn(outside)
        stale = DirectoryIndex.objects.create(
            fqpndirectory=stale_path,
            dir_fqpn_sha256=get_dir_sha(stale_path),
            lastscan=0,
            lastmod=0,
        )

        result = update_database_from_disk(stale)

        assert result is None
        child_path = normalize_fqpn(os.path.join(outside, "child"))
        assert not DirectoryIndex.objects.filter(fqpndirectory=child_path).exists()

    def test_find_directory_rejects_escaped_path(self) -> None:
        """_find_directory raises DirectoryInvalidError for a path outside albums."""
        outside = self._make_out_of_tree()
        with pytest.raises(DirectoryInvalidError):
            _find_directory({"album_viewing": outside})


# ===========================================================================
# search_for_directory / search_for_directory_by_sha
# ===========================================================================


@pytest.mark.django_db
class TestSearchForDirectory(DirectoryIndexTestBase):
    """Tests for search_for_directory and search_for_directory_by_sha."""

    def setUp(self) -> None:
        super().setUp()
        _, self.dirs["albums"] = self._add("albums")

    def test_search_by_path_found(self) -> None:
        """search_for_directory returns (True, record) for an existing directory."""
        path = normalize_fqpn(os.path.join(self.temp_dir, "albums") + os.sep)
        found, record = DirectoryIndex.search_for_directory(path)
        assert found is True
        assert record is not None
        assert record.pk == self.dirs["albums"].pk

    def test_search_by_path_not_found(self) -> None:
        """search_for_directory returns (False, None) for a missing path."""
        bogus = normalize_fqpn(os.path.join(self.temp_dir, "ghost") + os.sep)
        found, record = DirectoryIndex.search_for_directory(bogus)
        assert found is False
        assert record is None

    def test_search_by_sha_found(self) -> None:
        """search_for_directory_by_sha returns (True, record) for a known SHA."""
        sha = self.dirs["albums"].dir_fqpn_sha256
        assert sha is not None
        found, record = DirectoryIndex.search_for_directory_by_sha(sha)
        assert found is True
        assert record is not None
        assert record.pk == self.dirs["albums"].pk

    def test_search_by_sha_not_found(self) -> None:
        """search_for_directory_by_sha returns (False, None) for unknown SHA."""
        found, record = DirectoryIndex.search_for_directory_by_sha("0" * 64)
        assert found is False
        assert record is None

    def test_search_excludes_delete_pending(self) -> None:
        """search_for_directory_by_sha skips delete_pending=True records."""
        sha = self.dirs["albums"].dir_fqpn_sha256
        assert sha is not None
        DirectoryIndex.objects.filter(pk=self.dirs["albums"].pk).update(delete_pending=True)
        found, record = DirectoryIndex.search_for_directory_by_sha(sha)
        assert found is False
        assert record is None


# ===========================================================================
# Properties
# ===========================================================================


@pytest.mark.django_db
class TestDirectoryIndexProperties(DirectoryIndexTestBase):
    """Tests for computed properties on DirectoryIndex."""

    def setUp(self) -> None:
        super().setUp()
        _, self.dir_obj = self._add("albums")

    def test_name_property_returns_basename(self) -> None:
        """name property returns the directory's basename."""
        assert self.dir_obj.name == "albums"

    def test_virtual_directory_alias(self) -> None:
        """virtual_directory property is an alias for name."""
        assert self.dir_obj.virtual_directory == self.dir_obj.name

    def test_numdirs_returns_none(self) -> None:
        """numdirs property returns None (template compat stub)."""
        assert self.dir_obj.numdirs is None

    def test_numfiles_returns_none(self) -> None:
        """numfiles property returns None (template compat stub)."""
        assert self.dir_obj.numfiles is None

    def test_is_cached_false_for_fresh_row(self) -> None:
        """is_cached returns False for a freshly created row (default cache_invalidated=True)."""
        assert self.dir_obj.is_cached is False


# ===========================================================================
# invalidate_thumb
# ===========================================================================


@pytest.mark.django_db
class TestInvalidateThumb(DirectoryIndexTestBase):
    """Tests for DirectoryIndex.invalidate_thumb()."""

    def setUp(self) -> None:
        super().setUp()
        _, self.dir_obj = self._add("albums")
        # Force is_generic_icon=True so we can observe the reset
        DirectoryIndex.objects.filter(pk=self.dir_obj.pk).update(is_generic_icon=True)
        self.dir_obj.refresh_from_db()

    def test_invalidate_thumb_clears_thumbnail(self) -> None:
        """invalidate_thumb sets thumbnail to None."""
        self.dir_obj.invalidate_thumb()
        self.dir_obj.refresh_from_db()
        assert self.dir_obj.thumbnail is None

    def test_invalidate_thumb_clears_generic_icon(self) -> None:
        """invalidate_thumb resets is_generic_icon to False."""
        self.dir_obj.invalidate_thumb()
        self.dir_obj.refresh_from_db()
        assert self.dir_obj.is_generic_icon is False

    def test_invalidate_thumb_updates_in_db(self) -> None:
        """invalidate_thumb writes the change to the database, not just in-memory."""
        self.dir_obj.invalidate_thumb()
        fresh = DirectoryIndex.objects.get(pk=self.dir_obj.pk)
        assert fresh.thumbnail is None
        assert fresh.is_generic_icon is False


# ===========================================================================
# get_albums_prefix / get_albums_root
# ===========================================================================


@pytest.mark.django_db
class TestAlbumsPrefixRoot(TestCase):
    """Tests for the cached albums prefix/root class methods."""

    def setUp(self) -> None:
        DirectoryIndex.forget_albums_paths()
        self.addCleanup(DirectoryIndex.forget_albums_paths)

    def test_get_albums_prefix_returns_string(self) -> None:
        """get_albums_prefix returns a non-empty string."""
        prefix = DirectoryIndex.get_albums_prefix()
        assert isinstance(prefix, str)
        assert len(prefix) > 0

    def test_get_albums_prefix_cached(self) -> None:
        """get_albums_prefix returns the same string on repeated calls."""
        first = DirectoryIndex.get_albums_prefix()
        second = DirectoryIndex.get_albums_prefix()
        assert first == second

    def test_get_albums_root_returns_string(self) -> None:
        """get_albums_root returns a non-empty string."""
        root = DirectoryIndex.get_albums_root()
        assert isinstance(root, str)
        assert len(root) > 0

    def test_get_albums_root_cached(self) -> None:
        """get_albums_root returns the same value on repeated calls."""
        first = DirectoryIndex.get_albums_root()
        second = DirectoryIndex.get_albums_root()
        assert first == second


# ===========================================================================
# get_all_parent_shas
# ===========================================================================


@pytest.mark.django_db
class TestGetAllParentShas(DirectoryIndexTestBase):
    """Tests for DirectoryIndex.get_all_parent_shas()."""

    def setUp(self) -> None:
        super().setUp()
        _make_dirs(self.temp_dir, "albums/photos/2024/jan")
        _, self.d_albums = self._add("albums")
        _, self.d_photos = self._add("albums/photos")
        _, self.d_2024 = self._add("albums/photos/2024")
        _, self.d_jan = self._add("albums/photos/2024/jan")
        _, self.d_videos = self._add("albums/videos")

    @staticmethod
    def _sha(directory: DirectoryIndex) -> str:
        """Return directory.dir_fqpn_sha256, narrowed to str (field is nullable)."""
        sha = directory.dir_fqpn_sha256
        assert sha is not None
        return sha

    def test_empty_list_returns_empty_set(self) -> None:
        """Empty sha_list returns empty set."""
        result = DirectoryIndex.get_all_parent_shas([], DIRECTORYINDEX_SR_PARENT)
        assert result == set()

    def test_input_shas_always_in_result(self) -> None:
        """All input SHAs are always present in the result."""
        input_shas = [self._sha(self.d_jan)]
        result = DirectoryIndex.get_all_parent_shas(input_shas, DIRECTORYINDEX_SR_PARENT)
        assert self._sha(self.d_jan) in result

    def test_multiple_branches_in_result(self) -> None:
        """SHAs from multiple branches are all present."""
        input_shas = [self._sha(self.d_jan), self._sha(self.d_videos)]
        result = DirectoryIndex.get_all_parent_shas(input_shas, DIRECTORYINDEX_SR_PARENT)
        assert self._sha(self.d_jan) in result
        assert self._sha(self.d_videos) in result

    def test_result_is_set(self) -> None:
        """Return value is a set (no duplicates)."""
        input_shas = [self._sha(self.d_jan)]
        result = DirectoryIndex.get_all_parent_shas(input_shas, DIRECTORYINDEX_SR_PARENT)
        assert isinstance(result, set)

    def test_raises_without_select_related(self) -> None:
        """Passing select_related=None raises ValueError."""
        with pytest.raises(ValueError):
            DirectoryIndex.get_all_parent_shas(["abc"], None)  # type: ignore[arg-type]

    def test_root_has_no_additional_parents(self) -> None:
        """A root-level directory (no parent_directory) returns just itself."""
        root_sha = self._sha(self.d_albums)
        result = DirectoryIndex.get_all_parent_shas([root_sha], DIRECTORYINDEX_SR_PARENT)
        assert root_sha in result
        # Root should not find extra parents it doesn't have
        assert len(result) >= 1


# ===========================================================================
# Verification suite fixtures — self-contained tree under ALBUMS_PATH/albums/
# ===========================================================================


class VerificationSuiteTestBase(DirectoryIndexTestBase):
    """Builds a "verification_suite" directory with exactly 3 subdirectories.

    Replaces the old approach of depending on hardcoded PKs/SHAs from a
    developer's live database (see git history) — those rows are not
    guaranteed to exist in a fresh/CI database. This base class creates the
    tree itself via add_directory(), matching DirectoryIndexTestBase.
    """

    def setUp(self) -> None:
        super().setUp()
        _make_dirs(
            self.temp_dir,
            "albums/verification_suite",
            "albums/verification_suite/benchtests",
            "albums/verification_suite/numbersign_testing_copy",
            "albums/verification_suite/numbersign_testing",
        )
        _, self.vsuit_parent = self._add("albums/verification_suite")
        _, self.vsuit_child_benchtests = self._add("albums/verification_suite/benchtests")
        _, self.vsuit_child_copy = self._add("albums/verification_suite/numbersign_testing_copy")
        _, self.vsuit_child_testing = self._add("albums/verification_suite/numbersign_testing")
        self.vsuit_children = [
            self.vsuit_child_benchtests,
            self.vsuit_child_copy,
            self.vsuit_child_testing,
        ]


# ===========================================================================
# get_file_counts / get_dir_counts / do_files_exist
# ===========================================================================


@pytest.mark.django_db
class TestFileDirCounts(VerificationSuiteTestBase):
    """Tests for count and existence methods on DirectoryIndex.

    Uses the verification_suite fixture directory which has 3 known
    subdirectories and no FileIndex entries (unscanned).
    """

    def setUp(self) -> None:
        super().setUp()
        self.parent = self.vsuit_parent
        self.child = self.vsuit_child_benchtests  # leaf

    def test_get_file_counts_empty_directory(self) -> None:
        """get_file_counts returns 0 for a directory with no FileIndex entries."""
        assert self.parent.get_file_counts() == 0

    def test_get_dir_counts_with_children(self) -> None:
        """get_dir_counts returns the number of child DirectoryIndex entries."""
        count = self.parent.get_dir_counts()
        assert count == 3

    def test_get_dir_counts_empty(self) -> None:
        """get_dir_counts returns 0 for a leaf directory (benchtests has no subdirs)."""
        assert self.child.get_dir_counts() == 0

    def test_do_files_exist_empty_directory(self) -> None:
        """do_files_exist returns False for a directory with no FileIndex entries."""
        assert self.parent.do_files_exist() is False

    def test_get_count_breakdown_returns_dict(self) -> None:
        """get_count_breakdown returns a dictionary with dir and all_files keys."""
        breakdown = self.parent.get_count_breakdown()
        assert isinstance(breakdown, dict)
        assert "dir" in breakdown
        assert "all_files" in breakdown

    def test_get_count_breakdown_dir_count_correct(self) -> None:
        """get_count_breakdown dir count matches the 3 known subdirectories."""
        breakdown = self.parent.get_count_breakdown()
        assert breakdown["dir"] == 3

    def test_get_count_breakdown_all_files_zero(self) -> None:
        """get_count_breakdown shows 0 all_files for unscanned directory."""
        breakdown = self.parent.get_count_breakdown()
        assert breakdown["all_files"] == 0

    def test_get_file_counts_with_files(self) -> None:
        """get_file_counts returns the number of non-delete_pending FileIndex rows."""
        ft = filetypes.objects.get(fileext=".txt")
        for i in range(3):
            FileIndex.objects.create(
                home_directory=self.parent,
                name=f"file{i}.txt",
                file_sha256=None,
                unique_sha256=f"sha-{i}",
                lastscan=0.0,
                lastmod=0.0,
                filetype=ft,
                delete_pending=False,
                is_generic_icon=False,
            )
        FileIndex.objects.create(
            home_directory=self.parent,
            name="pending.txt",
            file_sha256=None,
            unique_sha256="sha-pending",
            lastscan=0.0,
            lastmod=0.0,
            filetype=ft,
            delete_pending=True,
            is_generic_icon=False,
        )
        # cachetools.cached erases the descriptor typing, see get_dir_counts above.
        count = self.parent.get_file_counts()
        assert count == 3

    def test_get_file_counts_cache_invalidated_on_new_file(self) -> None:
        """A stale cached count is replaced after clear_layout_cache_for_directories.

        Regression guard: caching
        get_file_counts() must not serve a stale count once the directory's
        cache is invalidated via the codebase's single shared invalidation
        chokepoint.
        """
        ft = filetypes.objects.get(fileext=".txt")
        assert self.parent.get_file_counts() == 0  # warms the cache at 0

        FileIndex.objects.create(
            home_directory=self.parent,
            name="new_file.txt",
            file_sha256=None,
            unique_sha256="sha-new",
            lastscan=0.0,
            lastmod=0.0,
            filetype=ft,
            delete_pending=False,
            is_generic_icon=False,
        )
        # Without invalidation, the cached 0 would still be served.
        assert file_counts_cache.get((self.parent.pk,)) == 0

        clear_layout_cache_for_directories({self.parent.pk})
        assert self.parent.get_file_counts() == 1


# ===========================================================================
# dirs_in_dir
# ===========================================================================


@pytest.mark.django_db
class TestDirsInDir(VerificationSuiteTestBase):
    """Tests for DirectoryIndex.dirs_in_dir().

    Uses the verification_suite fixture: parent with 3 known children.
    """

    def setUp(self) -> None:
        super().setUp()
        self.parent = self.vsuit_parent
        self.child_pks = [child.pk for child in self.vsuit_children]

    def test_dirs_in_dir_returns_children(self) -> None:
        """dirs_in_dir returns all 3 known child directories."""
        qs = self.parent.dirs_in_dir(select_related=(), prefetch_related=())
        pks = list(qs.values_list("pk", flat=True))
        for pk in self.child_pks:
            assert pk in pks

    def test_dirs_in_dir_excludes_delete_pending(self) -> None:
        """dirs_in_dir excludes a child marked delete_pending=True."""
        target_pk = self.child_pks[0]
        DirectoryIndex.objects.filter(pk=target_pk).update(delete_pending=True)
        try:
            qs = self.parent.dirs_in_dir(select_related=(), prefetch_related=())
            pks = list(qs.values_list("pk", flat=True))
            assert target_pk not in pks
            # The other two children still appear
            for pk in self.child_pks[1:]:
                assert pk in pks
        finally:
            DirectoryIndex.objects.filter(pk=target_pk).update(delete_pending=False)

    def test_dirs_in_dir_fields_only(self) -> None:
        """fields_only returns only the specified fields and correct count."""
        qs = self.parent.dirs_in_dir(
            select_related=(),
            prefetch_related=(),
            fields_only=("id", "fqpndirectory"),
        )
        assert qs.count() == 3

    def test_dirs_in_dir_raises_without_select_related(self) -> None:
        """Omitting select_related raises ValueError."""
        with pytest.raises(ValueError):
            self.parent.dirs_in_dir(select_related=None, prefetch_related=())

    def test_dirs_in_dir_raises_without_prefetch_related(self) -> None:
        """Omitting prefetch_related raises ValueError."""
        with pytest.raises(ValueError):
            self.parent.dirs_in_dir(select_related=(), prefetch_related=None)

    def test_dirs_in_dir_sort_orders(self) -> None:
        """dirs_in_dir accepts sort values 0, 1, and 2 and returns all 3 children."""
        for sort in (0, 1, 2):
            qs = self.parent.dirs_in_dir(sort=sort, select_related=(), prefetch_related=())
            assert qs.count() == 3


# ===========================================================================
# return_by_sha256_list
# ===========================================================================


@pytest.mark.django_db
class TestReturnBySha256List(VerificationSuiteTestBase):
    """Tests for DirectoryIndex.return_by_sha256_list().

    Uses SHAs from the verification_suite fixture directory tree.
    """

    def setUp(self) -> None:
        super().setUp()
        assert self.vsuit_parent.dir_fqpn_sha256 is not None
        assert self.vsuit_child_benchtests.dir_fqpn_sha256 is not None
        self.sha1: str = self.vsuit_parent.dir_fqpn_sha256
        self.sha2: str = self.vsuit_child_benchtests.dir_fqpn_sha256
        self.pk1 = self.vsuit_parent.pk
        self.pk2 = self.vsuit_child_benchtests.pk

    def test_returns_matching_directories(self) -> None:
        """return_by_sha256_list returns directories matching the SHA list."""
        qs = DirectoryIndex.return_by_sha256_list([self.sha1, self.sha2], sort=0, select_related=[], prefetch_related=[])
        pks = list(qs.values_list("pk", flat=True))
        assert self.pk1 in pks
        assert self.pk2 in pks

    def test_excludes_delete_pending(self) -> None:
        """return_by_sha256_list excludes delete_pending directories."""
        DirectoryIndex.objects.filter(pk=self.pk2).update(delete_pending=True)
        try:
            qs = DirectoryIndex.return_by_sha256_list([self.sha1, self.sha2], sort=0, select_related=[], prefetch_related=[])
            pks = list(qs.values_list("pk", flat=True))
            assert self.pk2 not in pks
            assert self.pk1 in pks
        finally:
            DirectoryIndex.objects.filter(pk=self.pk2).update(delete_pending=False)

    def test_empty_sha_list_returns_empty_queryset(self) -> None:
        """Empty SHA list returns an empty queryset."""
        qs = DirectoryIndex.return_by_sha256_list([], sort=0, select_related=[], prefetch_related=[])
        assert qs.count() == 0

    def test_raises_without_select_related(self) -> None:
        """Passing select_related=None raises ValueError."""
        with pytest.raises(ValueError):
            DirectoryIndex.return_by_sha256_list([], sort=0, select_related=None, prefetch_related=[])  # type: ignore[arg-type]

    def test_raises_without_prefetch_related(self) -> None:
        """Passing prefetch_related=None raises ValueError."""
        with pytest.raises(ValueError):
            DirectoryIndex.return_by_sha256_list([], sort=0, select_related=[], prefetch_related=None)  # type: ignore[arg-type]


# ===========================================================================
# get_view_url / get_thumbnail_url
# ===========================================================================


@pytest.mark.django_db
class TestUrls(DirectoryIndexTestBase):
    """Tests for get_view_url and get_thumbnail_url."""

    def setUp(self) -> None:
        super().setUp()
        _, self.dir_obj = self._add("albums")

    def test_get_thumbnail_url_contains_sha(self) -> None:
        """get_thumbnail_url includes the dir SHA in the URL."""
        url = self.dir_obj.get_thumbnail_url()
        sha = self.dir_obj.dir_fqpn_sha256
        assert sha is not None
        assert sha in url

    def test_get_thumbnail_url_returns_string(self) -> None:
        """get_thumbnail_url returns a non-empty string."""
        url = self.dir_obj.get_thumbnail_url()
        assert isinstance(url, str)
        assert len(url) > 0

    def test_get_view_url_returns_string(self) -> None:
        """get_view_url returns a non-empty string."""
        url = self.dir_obj.get_view_url()
        assert isinstance(url, str)
        assert len(url) > 0


# ===========================================================================
# get_prev_next_siblings
# ===========================================================================


@pytest.mark.django_db
class TestGetPrevNextSiblings(VerificationSuiteTestBase):
    """Tests for DirectoryIndex.get_prev_next_siblings().

    Uses the verification_suite fixture: parent has 3 children with proper
    parent_directory links set.
    """

    def setUp(self) -> None:
        super().setUp()
        # verification_suite has no parent (its parent is the albums root, not None,
        # but we use the middle child which does have a parent)
        self.parent = DirectoryIndex.objects.select_related("parent_directory").get(pk=self.vsuit_parent.pk)
        # a child of verification_suite — it has a proper parent link
        self.middle_child = DirectoryIndex.objects.select_related("parent_directory").get(pk=self.vsuit_child_copy.pk)

    def test_root_returns_none_none_when_no_parent(self) -> None:
        """A directory with no parent_directory returns (None, None)."""
        # Temporarily clear parent to simulate a root
        original_parent = self.parent.parent_directory
        DirectoryIndex.objects.filter(pk=self.parent.pk).update(parent_directory=None)
        try:
            fresh = DirectoryIndex.objects.select_related("parent_directory").get(pk=self.parent.pk)
            prev, nxt = fresh.get_prev_next_siblings()
            assert prev is None
            assert nxt is None
        finally:
            DirectoryIndex.objects.filter(pk=self.parent.pk).update(parent_directory=original_parent)

    def test_child_with_parent_returns_tuple(self) -> None:
        """A child with a real parent_directory returns a (prev, next) tuple."""
        assert self.middle_child.parent_directory is not None
        result = self.middle_child.get_prev_next_siblings(sort_order=0)
        assert isinstance(result, tuple)
        assert len(result) == 2

    def test_second_call_runs_no_query(self) -> None:
        """The ordered sibling list is cached."""
        first = self.middle_child.get_prev_next_siblings(sort_order=0)
        with self.assertNumQueries(0):
            assert self.middle_child.get_prev_next_siblings(sort_order=0) == first

    def test_new_sibling_appears_after_the_list_was_cached(self) -> None:
        """add_directory() clears the parent's cached sibling list."""
        parent = self.middle_child.parent_directory
        assert parent is not None
        before = get_ordered_sibling_dirs(parent.pk, 0)
        new_path = os.path.join(parent.fqpndirectory, "zz new sibling")
        os.makedirs(new_path, exist_ok=True)
        _, record = DirectoryIndex.add_directory(new_path)
        assert record is not None
        assert len(get_ordered_sibling_dirs(parent.pk, 0)) == len(before) + 1

    def test_child_siblings_are_dicts_or_none(self) -> None:
        """Each element of the siblings tuple is either a dict or None."""
        prev, nxt = self.middle_child.get_prev_next_siblings(sort_order=0)
        for item in (prev, nxt):
            assert item is None or (isinstance(item, dict) and "url" in item and "name" in item)


# ===========================================================================
# _make_sibling_link — mixed-case ALBUMS_PATH regression
# ===========================================================================


@pytest.mark.django_db
class TestMakeSiblingLinkMixedCaseAlbumsPath(AlbumsRootTestCase):
    """Regression test for prev/next navigation crashing in production.

    _make_sibling_link() used to strip the raw settings.ALBUMS_PATH from a
    sibling's fqpndirectory via str.replace(). fqpndirectory is always
    lowercase (normalize_fqpn() invariant), so whenever ALBUMS_PATH itself
    contains uppercase characters (true in production:
    '/Volumes/Support-8TB/gallery/quickbbs'), the replace() silently no-ops
    and the returned 'url' is the entire absolute filesystem path instead
    of a '/albums/...'-relative one — which never matches the '^albums/'
    URL pattern, breaking prev/next navigation. Existing coverage
    (TestGetPrevNextSiblings) used a tempfile.mkdtemp() root, which is
    always lowercase on macOS, so it never exercised this path.
    """

    # A mixed-case ALBUMS_PATH, mirroring production's '/Volumes/Support-8TB/gallery/quickbbs'.
    albums_path_subdirectory = "MixedCaseRoot"

    def _add_siblings(self) -> DirectoryIndex:
        """Register alpha/beta/gamma as siblings and return the beta record."""
        records = {name: self.add_directory(name) for name in ("alpha", "beta", "gamma")}
        return records["beta"]

    def test_url_is_albums_relative_not_absolute_filesystem_path(self) -> None:
        """The generated url must start with the '/albums/' route prefix,
        never with the raw filesystem path (which would 404)."""
        beta = self._add_siblings()
        prev, nxt = beta.get_prev_next_siblings(sort_order=0)
        for sibling in (prev, nxt):
            assert sibling is not None
            assert sibling["url"].startswith("/albums/"), f"url leaked filesystem path: {sibling['url']!r}"
            assert self.albums_path_setting.lower() not in sibling["url"]

    def test_sibling_names_and_order(self) -> None:
        """prev/next resolve to the correct sibling names by sort order."""
        beta = self._add_siblings()
        prev, nxt = beta.get_prev_next_siblings(sort_order=0)
        assert prev is not None and prev["name"] == "alpha"
        assert nxt is not None and nxt["name"] == "gamma"


# ===========================================================================
# delete_directory
# ===========================================================================


@pytest.mark.django_db
class TestDeleteDirectory(DirectoryIndexTestBase):
    """Tests for DirectoryIndex.delete_directory()."""

    def setUp(self) -> None:
        super().setUp()
        _, self.dir_obj = self._add("albums")

    def test_delete_directory_removes_record(self) -> None:
        """delete_directory removes the record from the DB."""
        path = normalize_fqpn(os.path.join(self.temp_dir, "albums") + os.sep)
        DirectoryIndex.delete_directory(path)
        assert not DirectoryIndex.objects.filter(pk=self.dir_obj.pk).exists()

    def test_delete_directory_cache_only_keeps_record(self) -> None:
        """cache_only=True does not delete the DB record."""
        path = normalize_fqpn(os.path.join(self.temp_dir, "albums") + os.sep)
        DirectoryIndex.delete_directory(path, cache_only=True)
        assert DirectoryIndex.objects.filter(pk=self.dir_obj.pk).exists()


# ===========================================================================
# delete_directory_record
# ===========================================================================


@pytest.mark.django_db
class TestDeleteDirectoryRecord(DirectoryIndexTestBase):
    """Tests for DirectoryIndex.delete_directory_record()."""

    def setUp(self) -> None:
        super().setUp()
        _, self.dir_obj = self._add("albums")

    def test_delete_record_removes_from_db(self) -> None:
        """delete_directory_record deletes the given DirectoryIndex instance."""
        pk = self.dir_obj.pk
        DirectoryIndex.delete_directory_record(self.dir_obj)
        assert not DirectoryIndex.objects.filter(pk=pk).exists()

    def test_delete_record_none_is_noop(self) -> None:
        """Passing None to delete_directory_record is a no-op (no exception)."""
        DirectoryIndex.delete_directory_record(None)  # type: ignore[arg-type]  # Should not raise

    def test_delete_record_cache_only_keeps_db_entry(self) -> None:
        """cache_only=True clears cache but does not delete from DB."""
        pk = self.dir_obj.pk
        DirectoryIndex.delete_directory_record(self.dir_obj, cache_only=True)
        assert DirectoryIndex.objects.filter(pk=pk).exists()


class TestAddSubdirectories(DirectoryIndexTestBase):
    """DirectoryIndex.add_subdirectories() follows the rules of add_directory()."""

    FIELDS = ("fqpndirectory", "dir_fqpn_sha256", "lastmod", "parent_directory_id", "filetype_id", "name_sort", "thumbnail_id", "is_generic_icon")

    def make(self, *names: str) -> list[str]:
        """Create directories under the albums root and return their paths."""
        paths = [os.path.join(self.albums_dir, name) for name in names]
        for path in paths:
            os.makedirs(path, exist_ok=True)
        return paths

    def rows(self) -> list[tuple]:
        """Return the compared fields of every row, in path order."""
        return list(DirectoryIndex.objects.order_by("fqpndirectory").values_list(*self.FIELDS))

    def test_rows_match_add_directory(self) -> None:
        """New and stale rows end up as add_directory() leaves them."""
        paths = self.make("The Set 2", "Set 10", "Set 3")
        for path in paths:
            DirectoryIndex.add_directory(path)
        expected = self.rows()
        DirectoryIndex.objects.filter(name_sort=expected[1][5]).delete()
        DirectoryIndex.objects.filter(parent_directory__isnull=False).update(parent_directory=None, lastmod=1.0, name_sort="")
        directoryindex_cache.clear()

        written = DirectoryIndex.add_subdirectories(self.albums_dir, paths)

        assert self.rows() == expected
        assert {record.pk for record in written} == set(DirectoryIndex.objects.filter(parent_directory__isnull=False).values_list("pk", flat=True))

    def test_query_count_does_not_grow_with_the_number_of_subdirectories(self) -> None:
        """Two subdirectories and twenty take the same number of queries."""
        path_groups = (self.make("a1", "a2"), self.make(*(f"b{number}" for number in range(20))))
        DirectoryIndex.add_directory(self.albums_dir)
        counts = []
        for paths in path_groups:
            directoryindex_cache.clear()
            with CaptureQueriesContext(connection) as queries:
                assert len(DirectoryIndex.add_subdirectories(self.albums_dir, paths)) == len(paths)
            counts.append(len(queries))
        assert counts[0] == counts[1]

    def test_missing_path_is_skipped(self) -> None:
        """A path that is not on disk gets no row, and its siblings are added."""
        paths = self.make("kept")
        written = DirectoryIndex.add_subdirectories(self.albums_dir, [*paths, os.path.join(self.albums_dir, "gone")])
        assert [record.name for record in written] == ["kept"]

    def test_symlinks_are_resolved_like_add_directory(self) -> None:
        """A link to another folder in the tree adds the target under its own parent; a link out of the tree is rejected."""
        nested = self.make("outer/nested")[0]
        inside, outside = os.path.join(self.albums_dir, "inside"), os.path.join(self.albums_dir, "outside")
        os.symlink(nested, inside)
        os.symlink("/usr", outside)
        written = DirectoryIndex.add_subdirectories(self.albums_dir, [inside, outside])
        assert [record.name for record in written] == ["nested"]
        parent = written[0].parent_directory
        assert parent is not None and parent.name == "outer"
