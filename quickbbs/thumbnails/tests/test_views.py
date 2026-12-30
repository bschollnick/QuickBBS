"""Web-layer tests for thumbnails/views.py — thumbnail_file / thumbnail_dir."""

from __future__ import annotations

import os
import re
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from filetypes.models import filetypes
from frontend.tests.test_views import ViewSmokeTestBase
from quickbbs.directoryindex import directoryindex_cache, update_database_from_disk
from quickbbs.fileindex import clear_fileindex_caches
from quickbbs.models import DirectoryIndex, FileIndex
from thumbnails.exceptions import ThumbnailGenerationError
from thumbnails.models import ThumbnailFiles

pytestmark = pytest.mark.web


def _thumbnail_columns_read(queries: CaptureQueriesContext) -> set[str]:
    """Return the thumbnail columns whose content the captured queries selected; LENGTH() reads only the size."""
    selected = " ".join(query["sql"].split(" FROM ")[0] for query in queries if query["sql"].startswith("SELECT"))
    return set(re.findall(r'(?<!LENGTH\()"thumbnails_thumbnailfiles"\."(\w+_thumb)"', selected))


class TestThumbnailEdgeCases(ViewSmokeTestBase):
    """Edge-case branches of thumbnail_file / thumbnail_dir not covered by
    the base happy-path smoke tests in frontend/tests/test_views.py."""

    def test_file_thumbnail_unknown_sha_is_client_error(self):
        """An unknown file SHA returns a 4xx, not a server error."""
        response = self.get(f"/thumbnail_file/{'0' * 64}")
        assert 400 <= response.status_code < 500

    def test_directory_thumbnail_unknown_sha_returns_404(self):
        """An unknown directory SHA returns 404."""
        response = self.get(f"/thumbnail_directory/{'0' * 64}")
        assert response.status_code == 404

    def test_file_thumbnail_invalid_size_normalizes_to_small(self):
        """An invalid ?size= value falls back to 'small' rather than erroring."""
        response = self.get(f"/thumbnail_file/{self.file_obj.file_sha256}?size=huge")
        assert response.status_code == 200
        assert response["Content-Type"].startswith("image/")

    def test_directory_thumbnail_generic_icon_when_no_cover_image(self):
        """A directory with no files falls back to the generic directory icon."""
        empty_dir_path = os.path.join(self.albums_dir, "empty_subdir")
        os.makedirs(empty_dir_path, exist_ok=True)
        _, empty_dir = DirectoryIndex.add_directory(empty_dir_path + "/")
        assert empty_dir is not None
        response = self.get(f"/thumbnail_directory/{empty_dir.dir_fqpn_sha256}")
        assert response.status_code == 200


class TestThumbnailCaching(ViewSmokeTestBase):
    """A browser that has the current thumbnail is not sent it again."""

    def test_an_unchanged_thumbnail_is_not_sent_again(self) -> None:
        """File and directory thumbnails are identified by the file's unique SHA256 and their size in bytes."""
        for path in (f"/thumbnail_file/{self.file_obj.file_sha256}", f"/thumbnail_directory/{self.dir_obj.dir_fqpn_sha256}"):
            with self.subTest(path=path):
                sent = self.get(path)
                etag = sent["ETag"]
                assert etag == f'"{self.file_obj.unique_sha256}-{len(sent.getvalue())}"'
                with CaptureQueriesContext(connection) as queries:
                    not_modified = self.get(path, HTTP_IF_NONE_MATCH=etag)
                assert not_modified.status_code == 304
                assert not_modified["ETag"] == etag
                assert "max-age=300" in not_modified["Cache-Control"]
                assert _thumbnail_columns_read(queries) == set()
                assert self.get(path, HTTP_IF_NONE_MATCH='"another-file"').status_code == 200

    def test_a_filetype_icon_has_no_etag(self) -> None:
        """The icon is replaced as soon as the file has a thumbnail."""
        FileIndex.objects.filter(pk=self.file_obj.pk).update(is_generic_icon=True)
        clear_fileindex_caches()
        response = self.get(f"/thumbnail_file/{self.file_obj.file_sha256}")
        assert response.status_code == 200
        assert not response.has_header("ETag")

    def test_a_remade_thumbnail_is_sent_again(self) -> None:
        """Remaking a thumbnail from the same file changes its ETag."""
        path = f"/thumbnail_file/{self.file_obj.file_sha256}"
        etag = self.get(path)["ETag"]
        ThumbnailFiles.objects.filter(sha256_hash=self.file_obj.file_sha256).update(small_thumb=b"remade")
        response = self.get(path, HTTP_IF_NONE_MATCH=etag)
        assert response.status_code == 200
        assert response.getvalue() == b"remade"


class TestDirectoryCover(ViewSmokeTestBase):
    """thumbnail_dir makes a missing cover thumbnail, and passes over a failed one."""

    def setUp(self) -> None:
        super().setUp()
        self.path = f"/thumbnail_directory/{self.dir_obj.dir_fqpn_sha256}"

    def test_a_cover_with_an_empty_record_gets_its_thumbnail(self) -> None:
        """A record without a picture, as scan --add_thumbnails creates, is filled by the request."""
        record = ThumbnailFiles.objects.create(sha256_hash=self.file_obj.file_sha256)
        FileIndex.objects.filter(pk=self.file_obj.pk).update(new_ftnail=record)
        assert self.get(self.path)["Content-Type"] == "image/jpeg"
        record.refresh_from_db()
        assert record.small_thumb

    def test_only_the_small_size_is_read(self) -> None:
        """The two larger sizes stay in the database."""
        self.get(self.path)
        directoryindex_cache.clear()
        with CaptureQueriesContext(connection) as queries:
            assert self.get(self.path)["Content-Type"] == "image/jpeg"
        assert _thumbnail_columns_read(queries) == {"small_thumb"}

    def test_a_failed_file_is_passed_over(self) -> None:
        """A damaged cover is replaced by the next file, and the directory row is left alone once it is chosen."""
        with open(os.path.join(self.albums_dir, "cover.jpg"), "wb") as damaged:
            damaged.write(b"not a picture")
        self.dir_obj.invalidate_cache()
        update_database_from_disk(self.dir_obj)
        directoryindex_cache.clear()

        assert not self.get(self.path).has_header("ETag")  # the icon: cover.jpg is tried first, and fails
        assert self.get(self.path)["ETag"].startswith(f'"{self.file_obj.unique_sha256}')
        with CaptureQueriesContext(connection) as queries:
            self.get(self.path)
        assert not [query["sql"] for query in queries if query["sql"].startswith("UPDATE")]

    def test_a_directory_of_failed_files_shows_the_icon_without_writing(self) -> None:
        """No request after the failure writes to the database."""
        FileIndex.objects.filter(pk=self.file_obj.pk).update(is_generic_icon=True)
        for _ in range(2):
            with CaptureQueriesContext(connection) as queries:
                response = self.get(self.path)
            assert response.status_code == 200
            assert not response.has_header("ETag")
            assert not [query["sql"] for query in queries if query["sql"].startswith("UPDATE")]


class TestFileThumbnailRequests(ViewSmokeTestBase):
    """thumbnail_file's sizes, links, failures and orphaned records."""

    def setUp(self) -> None:
        super().setUp()
        self.path = f"/thumbnail_file/{self.file_obj.file_sha256}"

    def test_each_size_sends_its_own_thumbnail(self) -> None:
        """?size= selects the stored size; no size, or an unknown one, sends the small one."""
        blobs = {"small": b"small picture", "medium": b"medium picture", "large": b"large picture"}
        record = ThumbnailFiles.objects.create(
            sha256_hash=self.file_obj.file_sha256, small_thumb=blobs["small"], medium_thumb=blobs["medium"], large_thumb=blobs["large"]
        )
        FileIndex.objects.filter(pk=self.file_obj.pk).update(new_ftnail=record)
        for query, size in (("", "small"), ("?size=small", "small"), ("?size=MEDIUM", "medium"), ("?size=large", "large"), ("?size=huge", "small")):
            with self.subTest(query=query):
                response = self.get(self.path + query)
                assert response.getvalue() == blobs[size]
                with CaptureQueriesContext(connection) as queries:
                    assert self.get(self.path + query, HTTP_IF_NONE_MATCH=response["ETag"]).status_code == 304
                assert _thumbnail_columns_read(queries) == set()

    def test_a_file_that_fails_later_shows_the_icon_to_a_browser_with_the_old_thumbnail(self) -> None:
        """The failed mark is checked before the browser's copy."""
        etag = self.get(self.path)["ETag"]
        FileIndex.set_generic_icon_for_sha(str(self.file_obj.file_sha256), is_generic=True)
        response = self.get(self.path, HTTP_IF_NONE_MATCH=etag)
        assert response.status_code == 200
        assert not response.has_header("ETag")

    def test_a_file_that_cannot_be_read_shows_the_icon(self) -> None:
        """The first request for a damaged file sends the icon and marks the file as failed."""
        with open(self.image_path, "wb") as damaged:
            damaged.write(b"not a picture")
        response = self.get(self.path)
        assert response.status_code == 200
        assert not response.has_header("ETag")
        self.file_obj.refresh_from_db()
        assert self.file_obj.is_generic_icon is True

    def test_an_error_while_sending_shows_the_icon_and_marks_the_file(self) -> None:
        """A stored thumbnail that cannot be sent is treated as a failed one."""
        self.get(self.path)
        with mock.patch.object(ThumbnailFiles, "send_thumbnail", side_effect=ThumbnailGenerationError("unreadable")):
            assert self.get(self.path).status_code == 200
        self.file_obj.refresh_from_db()
        assert self.file_obj.is_generic_icon is True

    def test_a_link_shows_the_cover_of_its_folder(self) -> None:
        """An .alias has no thumbnail record of its own. (.link is a generic type, which always shows its icon.)"""
        link = FileIndex.objects.create(
            home_directory=self.dir_obj,
            virtual_directory=self.dir_obj,
            name="elsewhere.alias",
            file_sha256="a" * 64,
            unique_sha256="b" * 64,
            lastscan=0.0,
            lastmod=0.0,
            filetype=filetypes.objects.get(fileext=".alias"),
        )
        response = self.get(f"/thumbnail_file/{link.file_sha256}")
        assert response["ETag"].startswith(f'"{self.file_obj.unique_sha256}')
        assert not ThumbnailFiles.objects.filter(sha256_hash=link.file_sha256).exists()

    def test_a_missing_file_does_not_fail_its_copies(self) -> None:
        """The request sends the icon, and a copy at another path is not marked as failed."""
        copy = FileIndex.objects.create(
            home_directory=self.dir_obj,
            name="copy.jpg",
            file_sha256=self.file_obj.file_sha256,
            unique_sha256="b" * 64,
            lastscan=0.0,
            lastmod=0.0,
            filetype=self.file_obj.filetype,
        )
        os.remove(self.image_path)
        response = self.get(self.path)
        assert response.status_code == 200
        assert not response.has_header("ETag")
        copy.refresh_from_db()
        assert copy.is_generic_icon is False

    def test_a_record_without_a_file_is_deleted(self) -> None:
        """A thumbnail record that no file uses answers 400 and is removed."""
        orphan = ThumbnailFiles.objects.create(sha256_hash="c" * 64)
        assert self.get(f"/thumbnail_file/{orphan.sha256_hash}").status_code == 400
        assert not ThumbnailFiles.objects.filter(pk=orphan.pk).exists()
