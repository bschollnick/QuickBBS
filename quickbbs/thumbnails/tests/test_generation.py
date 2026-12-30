"""Tests for how ThumbnailFiles generates, stores and gives up on thumbnails, with the engine replaced by a mock."""

from __future__ import annotations

from unittest import mock

import pytest
from django.test import override_settings

from filetypes.models import filetypes
from quickbbs.models import DirectoryIndex, FileIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase
from thumbnails.engine import ThumbnailResult
from thumbnails.exceptions import MediaProcessingError
from thumbnails.models import THUMBNAILFILES_PR_FILEINDEX_FILETYPE, ThumbnailFiles

pytestmark = pytest.mark.api

THUMBNAILS = ThumbnailResult({"small": b"small", "medium": b"medium", "large": b"large"}, "JPEG")
EMPTY = ThumbnailResult({"small": b"", "medium": b"", "large": b""}, "JPEG")
FILE_SHA = "d" * 64


class TestGeneration(AlbumsRootTestCase):
    """get_or_create_thumbnail_record's choice of backend and handling of each outcome."""

    def setUp(self) -> None:
        super().setUp()
        self.directory = self.add_directory()
        self._flag_directory(False)

    def _flag_directory(self, flagged: bool) -> None:
        """Set whether the directory is flagged for rescanning."""
        DirectoryIndex.objects.filter(pk=self.directory.pk).update(cache_invalidated=flagged)

    def _add_file(self, name: str, *, failed: bool = False) -> FileIndex:
        """Create the record of a file; every file made here has the same content SHA."""
        return FileIndex.objects.create(
            home_directory=self.directory,
            name=name,
            file_sha256=FILE_SHA,
            unique_sha256=name.encode().hex().ljust(64, "0")[:64],
            lastscan=0.0,
            lastmod=0.0,
            filetype=filetypes.objects.get(fileext="." + name.rpartition(".")[2]),
            is_generic_icon=failed,
        )

    def _generate(self, *outcomes: ThumbnailResult | Exception, suppress_save: bool = False) -> tuple[ThumbnailFiles, mock.Mock]:
        """Generate FILE_SHA's thumbnail with the engine giving each outcome in turn; return the record and the engine mock."""
        with mock.patch("thumbnails.models.create_thumbnails_from_path", side_effect=outcomes) as engine:
            record = ThumbnailFiles.get_or_create_thumbnail_record(
                FILE_SHA,
                suppress_save=suppress_save,
                prefetch_related_thumbnail=THUMBNAILFILES_PR_FILEINDEX_FILETYPE,
                select_related_fileindex=("filetype",),
            )
        return record, engine

    def _assert_backends(self, name: str, *backends: str) -> None:
        """Check which backends were asked for, after the first `len(backends) - 1` give white thumbnails."""
        file = self._add_file(name)
        _, engine = self._generate(*[THUMBNAILS] * len(backends), suppress_save=True)
        assert [call.kwargs["backend"] for call in engine.call_args_list] == list(backends)
        assert engine.call_args.args[0] == file.full_filepathname
        ThumbnailFiles.objects.all().delete()
        file.delete()

    def test_each_kind_of_file_uses_its_backend(self) -> None:
        """Images, videos and PDFs each have their own backend selector."""
        for name, backend in (("photo.jpg", "auto"), ("clip.mp4", "corevideo"), ("manual.pdf", "pdf")):
            with self.subTest(name=name):
                self._assert_backends(name, backend)

    @override_settings(MAC_OPTIMIZATION_WHITECHECK=True)
    def test_a_white_thumbnail_is_retried_with_the_cross_platform_backend(self) -> None:
        """Each kind of file is retried once, with its own cross-platform backend."""
        with mock.patch("thumbnails.models._is_suspect_all_white", return_value=True):
            for name, first, retry in (("photo.jpg", "auto", "image"), ("clip.mp4", "corevideo", "video"), ("manual.pdf", "pdf", "pymupdf")):
                with self.subTest(name=name):
                    self._assert_backends(name, first, retry)

    def test_every_size_is_stored(self) -> None:
        """The three sizes are saved in their own columns."""
        self._add_file("photo.jpg")
        record, _ = self._generate(THUMBNAILS)
        stored = ThumbnailFiles.objects.get(pk=record.pk)
        assert [bytes(blob or b"") for blob in (stored.small_thumb, stored.medium_thumb, stored.large_thumb)] == [b"small", b"medium", b"large"]

    def test_a_failure_marks_every_copy_of_the_file(self) -> None:
        """An empty result, unreadable media and an unexpected error all fail the file and store nothing."""
        for name in ("photo.jpg", "clip.mp4", "manual.pdf"):
            for outcome in (EMPTY, MediaProcessingError("unreadable"), RuntimeError("unexpected")):
                with self.subTest(name=name, outcome=outcome):
                    file, copy = self._add_file(name), self._add_file(f"copy of {name}")
                    record, _ = self._generate(outcome, suppress_save=True)
                    assert not record.small_thumb
                    assert set(FileIndex.objects.filter(file_sha256=FILE_SHA).values_list("is_generic_icon", flat=True)) == {True}
                    ThumbnailFiles.objects.all().delete()
                    file.delete()
                    copy.delete()

    def test_a_missing_file_is_marked_for_removal(self) -> None:
        """Only the missing file is marked; its copies keep their chance of a thumbnail."""
        self._add_file("photo.jpg")
        self._add_file("copy of photo.jpg")
        self._generate(FileNotFoundError("gone"))
        files = FileIndex.objects.filter(file_sha256=FILE_SHA)
        assert sorted(files.values_list("delete_pending", flat=True)) == [False, True]
        assert set(files.values_list("is_generic_icon", flat=True)) == {False}

    def test_a_failed_file_is_retried_only_in_a_flagged_directory(self) -> None:
        """A retry that succeeds clears the failed mark."""
        file = self._add_file("photo.jpg", failed=True)
        _, engine = self._generate(THUMBNAILS)
        engine.assert_not_called()

        self._flag_directory(True)
        record, engine = self._generate(THUMBNAILS)
        engine.assert_called_once()
        assert record.small_thumb == b"small"
        file.refresh_from_db()
        assert file.is_generic_icon is False
