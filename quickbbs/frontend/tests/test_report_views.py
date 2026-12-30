"""Tests for frontend/report_views.py — duplicate-files report (api helper + web view)."""

from __future__ import annotations

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client

from filetypes.models import filetypes
from frontend.report_views import _get_duplicate_sha_data
from frontend.tests.test_views import assert_not_login_redirect
from quickbbs.models import DirectoryIndex, FileIndex
from quickbbs.tests.albums_root import AlbumsRootTestCase


def _get_ft(fileext: str) -> filetypes:
    """Return filetypes object for a given extension."""
    return filetypes.objects.get(fileext=fileext)


def _sha(prefix: str) -> str:
    """Return a 64-char hex-like string padded with zeros."""
    return (prefix + "0" * 64)[:64]


def _make_fileindex(directory: DirectoryIndex, name: str, file_sha: str, unique_sha: str, ft: filetypes) -> FileIndex:
    """Create a minimal FileIndex record without touching the filesystem."""
    return FileIndex.objects.create(
        home_directory=directory,
        name=name,
        file_sha256=file_sha,
        unique_sha256=unique_sha,
        lastscan=0.0,
        lastmod=0.0,
        filetype=ft,
        delete_pending=False,
        is_generic_icon=False,
    )


class DuplicateReportTestBase(AlbumsRootTestCase):
    """Common tempdir/ALBUMS_PATH setup plus a >5-duplicate FileIndex fixture."""

    def setUp(self) -> None:
        super().setUp()
        self.dir_obj = self.add_directory()
        ft = _get_ft(".txt")

        # 6 files sharing one SHA — triggers the dupe_count__gt=5 filter.
        self.dup_sha = _sha("dup")
        for i in range(6):
            _make_fileindex(self.dir_obj, f"dup_{i}.txt", self.dup_sha, _sha(f"u{i}"), ft)

        # A file with a unique SHA — must not appear in the report.
        _make_fileindex(self.dir_obj, "unique.txt", _sha("solo"), _sha("usolo"), ft)


@pytest.mark.api
class TestGetDuplicateShaData(DuplicateReportTestBase):
    """api-layer: _get_duplicate_sha_data aggregation logic."""

    def test_no_duplicates_returns_empty(self):
        """When no SHA appears more than 5 times, an empty result is returned."""
        FileIndex.objects.filter(file_sha256=self.dup_sha).delete()
        result = _get_duplicate_sha_data()
        assert result == {"groups": [], "total_shas": 0, "total_files": 0}

    def test_duplicate_group_included(self):
        """A SHA appearing 6 times is reported as one group with 6 files."""
        result = _get_duplicate_sha_data()
        assert result["total_shas"] == 1
        assert result["total_files"] == 6
        assert len(result["groups"]) == 1
        group = result["groups"][0]
        assert group["sha256"] == self.dup_sha
        assert group["count"] == 6
        assert len(group["files"]) == 6

    def test_unique_file_excluded(self):
        """A file whose SHA is not duplicated is not included in any group."""
        result = _get_duplicate_sha_data()
        all_names = {f["name"] for group in result["groups"] for f in group["files"]}
        assert "unique.txt" not in all_names


@pytest.mark.web
class TestDuplicateFilesReportView(DuplicateReportTestBase):
    """web-layer: duplicate_files_report via /reports/duplicate_files.html"""

    REPORT_URL = "/reports/duplicate_files.html"

    def setUp(self) -> None:
        super().setUp()
        self.client = Client()
        self.user = get_user_model().objects.create_user(username="reportadmin", password="pw", is_staff=True)
        self.client.force_login(self.user)

    def _get_report(self):
        """Return the rendered report response, guarded against the login redirect.

        Returns:
            The test-client response for REPORT_URL.

        Raises:
            AssertionError: If restricted access redirected to the login page,
                making the caller's assertion inconclusive.
        """
        response = self.client.get(self.REPORT_URL, secure=True)
        assert_not_login_redirect(response, self.REPORT_URL)
        return response

    def test_report_returns_200(self):
        """The report page renders for an administrator, and no cache may keep it."""
        response = self._get_report()
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]

    def test_report_shows_duplicate_sha(self):
        """The rendered report includes the duplicated SHA256."""
        response = self._get_report()
        assert self.dup_sha.encode() in response.content

    def test_anonymous_visitor_is_sent_to_login(self):
        """A visitor who is not logged in is redirected to the login page."""
        self.client.logout()
        response = self.client.get(self.REPORT_URL, secure=True)
        assert response.status_code == 302
        assert response["Location"].startswith(settings.LOGIN_URL)

    def test_ordinary_user_is_refused(self):
        """A logged-in user who is not an administrator gets 403 and none of the report."""
        self.client.force_login(get_user_model().objects.create_user(username="ordinary", password="pw"))
        response = self.client.get(self.REPORT_URL, secure=True)
        assert response.status_code == 403
        assert self.dup_sha.encode() not in response.content
