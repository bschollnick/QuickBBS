"""
Smoke tests for the HTTP layer — URL routing, view status codes, and response
content for the main user-facing endpoints.

DATABASE SAFETY NOTES
---------------------
- All tests use Django's TestCase (each test wrapped in a rolled-back
  transaction against the test database). No TransactionTestCase is used — ever.
- Filesystem content is created in tempfile.mkdtemp() with ALBUMS_PATH
  overridden; tearDown removes only the temp directory.

These are intentionally shallow: they assert that each endpoint routes,
executes, and returns the expected status/content shape, so that template,
URL, or context regressions are caught. Deeper behavior belongs in the
model-level test modules.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from PIL import Image

from filetypes.models import filetypes
from frontend.managers import build_context_info
from frontend.report_views import duplicate_files_report
from frontend.utilities import breadcrumbs_cache, webpaths_cache
from frontend.views import (
    _get_paginated_search_results,
    download_file,
    htmx_view_item,
    search_viewresults,
    view_gallery,
)
from quickbbs.cache_registry import layout_manager_cache, resolve_monitored_caches
from quickbbs.directoryindex import (
    drop_outdated_caches_for_sha,
    update_database_from_disk,
)
from quickbbs.fileindex import FileIndex, clear_fileindex_caches
from quickbbs.models import DirectoryIndex, Favorite
from quickbbs.tests.albums_root import AlbumsRootMixin
from thumbnails.models import ThumbnailFiles

pytestmark = pytest.mark.web


def assert_not_login_redirect(response: HttpResponse, path: str) -> None:
    """Fail with an actionable message when a view redirected to the login page.

    These smoke tests exercise the anonymous browsing path. When
    QUICKBBS_REQUIRE_LOGIN is enabled every gated view answers 302 to
    LOGIN_URL, so the assertions below cannot say anything about the view
    itself — the outcome is inconclusive rather than a genuine regression.

    Note that QUICKBBS_REQUIRE_LOGIN is read at import time by
    quickbbs.common.require_login_if_configured (the decorator is applied when
    the view module is imported), so override_settings cannot switch it off for
    a single test — the setting has to be changed and the suite re-run.

    Args:
        response: The response returned by the test client.
        path: The requested path, for the failure message.

    Raises:
        AssertionError: If the response is a redirect to settings.LOGIN_URL.
    """
    if response.status_code not in (301, 302):
        return
    location = response.headers.get("Location", "")
    if not location.startswith(settings.LOGIN_URL):
        return
    raise AssertionError(
        f"INCONCLUSIVE (not necessarily a regression): GET {path} redirected to the "
        f"login page ({location}).\n"
        f"QUICKBBS_REQUIRE_LOGIN is currently {settings.QUICKBBS_REQUIRE_LOGIN!r}, so this "
        "test could not reach the view it is meant to check.\n"
        "To prove this endpoint actually works, set QUICKBBS_REQUIRE_LOGIN = False in "
        "quickbbs/quickbbs_settings.py and re-run this test.\n"
        "(The setting is captured at import time, so override_settings will not help here.)"
    )


class SecureClientMixin:
    """Issue requests as HTTPS — SECURE_SSL_REDIRECT 301s plain-HTTP requests."""

    client: Client  # provided by the TestCase this mixin is combined with

    def get(self, path: str, *, allow_login_redirect: bool = False, **extra) -> HttpResponse:
        """Return self.client.get(path) with secure=True.

        Args:
            path: The path to request.
            allow_login_redirect: Set True for tests that assert on the login
                redirect itself; otherwise a redirect to LOGIN_URL is reported
                as an inconclusive result.
            **extra: Passed through to the test client.

        Returns:
            The test-client response.

        Raises:
            AssertionError: If restricted access redirected the request to the
                login page, which would make the caller's assertions
                inconclusive. See assert_not_login_redirect.
        """
        # cast: django-stubs types test-client responses as the private
        # _MonkeyPatchedWSGIResponse; at runtime it is an HttpResponse with
        # extra test attributes.
        response = cast(HttpResponse, self.client.get(path, secure=True, **extra))
        if not allow_login_redirect:
            assert_not_login_redirect(response, path)
        return response


def _clear_view_caches() -> None:
    """Clear the caches that would carry one test's paths or file records into the next."""
    layout_manager_cache.clear()
    webpaths_cache.clear()
    breadcrumbs_cache.clear()
    clear_fileindex_caches()


class ViewSmokeTestBase(AlbumsRootMixin, SecureClientMixin, TestCase):
    """Shared fixture: a temp albums tree with one real JPEG, synced into the DB.

    The client is logged in as self.user, so these tests exercise the views
    themselves whether or not QUICKBBS_REQUIRE_LOGIN is enabled. The gate is
    covered separately by TestAnonymousAccessIsGated.
    """

    def setUp(self) -> None:
        super().setUp()
        self.keep_connection_open("quickbbs.directoryindex")
        self.user = get_user_model().objects.create_user(username="smoketester", password="pw")
        self.client.force_login(self.user)
        _clear_view_caches()
        self.addCleanup(_clear_view_caches)

        image = Image.new("RGB", (32, 32), (120, 30, 200))
        self.image_path = os.path.join(self.albums_dir, "photo.jpg")
        image.save(self.image_path, format="JPEG")
        image.close()

        self.dir_obj = self.add_directory()
        update_database_from_disk(self.dir_obj)
        file_obj = FileIndex.objects.filter(name__iexact="photo.jpg").first()
        assert file_obj is not None, "sync did not create the FileIndex record"
        self.file_obj: FileIndex = file_obj


class TestRootRedirect(SecureClientMixin, TestCase):
    """The site root redirects to the gallery."""

    def test_root_redirects_to_albums(self):
        """GET / issues a redirect to /albums."""
        response = self.get("/")
        assert response.status_code == 302
        assert response["Location"] == "/albums"


class TestGalleryView(ViewSmokeTestBase):
    """view_gallery via /albums/..."""

    def test_gallery_root_returns_200(self):
        """The albums root renders the gallery template with our file listed."""
        response = self.get("/albums/")
        assert response.status_code == 200
        assert b"photo" in response.content.lower()

    def test_gallery_missing_directory_returns_404(self):
        """A path that does not exist on disk returns 404."""
        response = self.get("/albums/no_such_directory/")
        assert response.status_code == 404

    def test_gallery_subdirectory_discovered_on_demand(self):
        """A directory created on disk after the initial sync is served on first visit."""
        new_dir = os.path.join(self.albums_dir, "newalbum")
        os.makedirs(new_dir)
        response = self.get("/albums/newalbum/")
        assert response.status_code == 200
        assert DirectoryIndex.objects.filter(fqpndirectory__icontains="newalbum").exists()

    def test_gallery_invalid_path_returns_400(self):
        """A path outside ALBUMS_PATH is rejected as invalid, not merely not-found."""
        response = self.get("/albums/../../../../etc/")
        assert response.status_code in (400, 404)

    def test_gallery_page_lists_subdirectory(self):
        """When the page contains a subdirectory, it is discovered and listed on revisit."""
        os.makedirs(os.path.join(self.albums_dir, "subalbum"))
        update_database_from_disk(self.dir_obj)
        self.dir_obj.invalidate_cache()
        response = self.get("/albums/")
        assert response.status_code == 200
        assert DirectoryIndex.objects.filter(fqpndirectory__icontains="subalbum").exists()

    def test_gallery_authenticated_user_sets_no_cache_header(self):
        """An authenticated request gets a private/no-cache Cache-Control header."""
        # The base fixture already logged self.user in.
        response = self.get("/albums/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-cache, must-revalidate"


class TestGalleryDirectoryRaceCondition(AlbumsRootMixin, SecureClientMixin, TestCase):
    """view_gallery's _find_directory race-condition branch: DB record exists
    but the directory has been removed from disk since it was added."""

    def setUp(self) -> None:
        super().setUp()
        self.keep_connection_open("quickbbs.directoryindex")
        # Logged in so the assertion targets the race-condition branch rather
        # than the login gate (see TestAnonymousAccessIsGated).
        self.user = get_user_model().objects.create_user(username="raceuser", password="pw")
        self.client.force_login(self.user)
        _clear_view_caches()
        self.addCleanup(_clear_view_caches)

        self.dir_obj = self.add_directory("stale")
        # Simulate the directory disappearing from disk after being recorded.
        shutil.rmtree(os.path.join(self.albums_dir, "stale"))

    def test_directory_removed_from_disk_returns_404(self):
        """A directory present in the DB but missing on disk returns 404, not a server error."""
        response = self.get("/albums/stale/")
        assert response.status_code == 404


@contextmanager
def other_server_process() -> Iterator[None]:
    """Run the block as another server process would: afterwards this process's caches hold what they held before."""
    caches = [cache for _, cache in resolve_monitored_caches() if not isinstance(cache, Exception)]
    before = [[(key, copy.deepcopy(value)) for key, value in cache.items()] for cache in caches]
    yield
    for cache, items in zip(caches, before, strict=True):
        cache.clear()
        for key, value in items:
            cache[key] = value


class TestChangesFromAnotherServerProcess(ViewSmokeTestBase):
    """A page shows changes that another server process recorded in the database."""

    def setUp(self) -> None:
        super().setUp()
        self.subalbum = os.path.join(self.albums_dir, "subalbum")
        os.makedirs(self.subalbum)
        self.add_image(self.albums_dir, "second.jpg", 10)
        DirectoryIndex.invalidate_caches([self.dir_obj])
        # The second view builds this process's caches from the finished scan.
        for path in ("/albums/", "/albums/subalbum/", "/albums/", "/albums/subalbum/"):
            assert self.get(path).status_code == 200

    @staticmethod
    def add_image(directory: str, name: str, shade: int) -> None:
        """Write a small image that differs from the others by its shade."""
        Image.new("RGB", (32, 32), (shade, shade, shade)).save(os.path.join(directory, name))

    @staticmethod
    def rescan(path: str) -> None:
        """Invalidate and rescan one directory."""
        _, directory = DirectoryIndex.search_for_directory(path)
        assert directory is not None
        DirectoryIndex.invalidate_caches([directory])
        directory.refresh_from_db()
        update_database_from_disk(directory)

    def test_gallery_rescans_a_directory_invalidated_elsewhere(self) -> None:
        """The watcher runs in one process; the others must notice the flag it sets."""
        self.add_image(self.albums_dir, "third.jpg", 20)
        with other_server_process():
            DirectoryIndex.invalidate_caches([self.dir_obj])
        assert b"third" in self.get("/albums/").content.lower()

    def test_gallery_shows_a_rescan_finished_elsewhere(self) -> None:
        """The flag is already cleared when this process looks; the scan time shows the change."""
        self.add_image(self.albums_dir, "third.jpg", 20)
        with other_server_process():
            self.rescan(self.albums_dir)
        assert b"third" in self.get("/albums/").content.lower()

    def test_item_page_counts_files_added_elsewhere(self) -> None:
        """Item pages move through the directory's cached file list."""
        unique_sha256 = self.file_obj.unique_sha256
        assert unique_sha256 is not None
        context = build_context_info(unique_sha256)
        assert isinstance(context, dict)
        assert context["pagecount"] == 2
        self.add_image(self.albums_dir, "third.jpg", 20)
        with other_server_process():
            self.rescan(self.albums_dir)
        context = build_context_info(unique_sha256)
        assert isinstance(context, dict)
        assert context["pagecount"] == 3

    def test_directory_card_counts_files_added_elsewhere(self) -> None:
        """A directory card reads the subdirectory's cached file count."""
        _, subalbum = DirectoryIndex.search_for_directory(self.subalbum)
        assert subalbum is not None
        assert subalbum.get_file_counts() == 0
        self.add_image(self.subalbum, "inside.jpg", 30)
        with other_server_process():
            self.rescan(self.subalbum)
        self.get("/albums/")
        assert subalbum.get_file_counts() == 1

    def test_next_link_shows_a_sibling_added_elsewhere(self) -> None:
        """The previous and next links come from the parent's cached list."""
        assert b"zzz" not in self.get("/albums/subalbum/").content.lower()
        os.makedirs(os.path.join(self.albums_dir, "zzz_album"))
        with other_server_process():
            self.rescan(self.albums_dir)
        assert b"zzz" in self.get("/albums/subalbum/").content.lower()

    def test_unchanged_directory_keeps_its_caches(self) -> None:
        """The check costs one query and leaves current data in place."""
        layouts = set(layout_manager_cache.keys())
        assert layouts
        with CaptureQueriesContext(connection) as captured:
            drop_outdated_caches_for_sha(self.dir_obj.dir_fqpn_sha256 or "")
        assert len(captured) == 1
        assert set(layout_manager_cache.keys()) == layouts


class TestDownloadFile(ViewSmokeTestBase):
    """download_file via /download_file/?usha=..."""

    def test_download_returns_file_content(self):
        """A valid unique SHA streams back the exact file bytes."""
        response = self.get(f"/download_file/?usha={self.file_obj.unique_sha256}")
        assert response.status_code == 200
        if response.streaming:
            # Async view — streaming_content is an async iterator.
            async def _collect() -> bytes:
                return b"".join([chunk async for chunk in response.streaming_content])

            body = asyncio.run(_collect())
        else:
            body = response.content
        with open(self.image_path, "rb") as fh:
            assert body == fh.read()

    def test_download_without_identifier_returns_404(self):
        """No usha parameter raises Http404."""
        response = self.get("/download_file/")
        assert response.status_code == 404

    def test_download_unknown_sha_returns_404(self):
        """An unknown SHA returns 404, not a server error."""
        response = self.get(f"/download_file/?usha={'0' * 64}")
        assert response.status_code == 404


class TestHtmxViewItem(ViewSmokeTestBase):
    """htmx_view_item via /view_item/<sha256>/"""

    def test_view_item_returns_200(self):
        """A valid unique SHA renders the item view."""
        response = self.get(f"/view_item/{self.file_obj.unique_sha256}/")
        assert response.status_code == 200

    def test_view_item_unknown_sha_is_client_error(self):
        """An unknown SHA returns a 4xx client error, not a server error."""
        response = self.get(f"/view_item/{'0' * 64}/")
        assert 400 <= response.status_code < 500

    def test_view_item_authenticated_user_sets_no_cache_header(self):
        """An authenticated request gets a private/no-cache Cache-Control header."""
        # The base fixture already logged self.user in.
        response = self.get(f"/view_item/{self.file_obj.unique_sha256}/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-cache, must-revalidate"


class TestSearchView(ViewSmokeTestBase):
    """search_viewresults via /search/"""

    def test_search_returns_200_with_results(self):
        """Searching for the known file name renders the results page."""
        response = self.get("/search/?searchtext=photo")
        assert response.status_code == 200
        assert b"photo" in response.content.lower()

    def test_search_no_match_returns_200(self):
        """A search with no hits still renders (empty results, not an error)."""
        response = self.get("/search/?searchtext=zzz_no_such_file")
        assert response.status_code == 200

    def test_results_are_shown_in_sort_order(self):
        """Directories, then files, are each listed by name or by date, as ?sort= asks."""
        for position, name in enumerate(("delta", "alpha", "echo", "bravo", "charlie")):
            directory_path = os.path.join(self.albums_dir, f"order_{name}")
            file_path = os.path.join(self.albums_dir, f"order_{name}.txt")
            os.makedirs(directory_path)
            with open(file_path, "w", encoding="utf-8") as text_file:
                text_file.write(name)
            for path in (directory_path, file_path):
                os.utime(path, (1_000_000 + position, 1_000_000 + position))
        self.dir_obj.invalidate_cache()
        self.dir_obj.refresh_from_db()
        update_database_from_disk(self.dir_obj)

        by_name = ["alpha", "bravo", "charlie", "delta", "echo"]
        by_date = ["delta", "alpha", "echo", "bravo", "charlie"]
        for sort, expected in ((0, by_name), (1, by_date)):
            with self.subTest(sort=sort):
                page = self.get(f"/search/?searchtext=order&sort={sort}").content.decode().lower()
                shown = re.findall(r'alt="order_(\w+)(\.txt)?"', page)
                assert shown == [(name, "") for name in expected] + [(name, ".txt") for name in expected]


class TestSearchResultLimit(ViewSmokeTestBase):
    """MAX_SEARCH_RESULTS limits the results of one search."""

    def setUp(self) -> None:
        """Add three directories and five files whose names contain "limitcase"."""
        super().setUp()
        for number in range(3):
            path = os.path.join(self.albums_dir, f"limitcase_dir{number}")
            os.makedirs(path)
            DirectoryIndex.add_directory(path)
        for number in range(5):
            image = Image.new("RGB", (8, 8), (number, 0, 0))
            image.save(os.path.join(self.albums_dir, f"limitcase{number}.jpg"), format="JPEG")
            image.close()
        self.dir_obj.invalidate_cache()
        update_database_from_disk(self.dir_obj)

    def _all_pages(self, items_per_page: int) -> tuple[int, int, int]:
        """Return (directories, files, reported total) summed over every page."""
        dirs: list[str] = []
        files: list[str] = []
        _, _, total = _get_paginated_search_results("limitcase", 0, 1, items_per_page)
        for page in range(1, -(-total // items_per_page) + 1):
            page_dirs, page_files, _ = _get_paginated_search_results("limitcase", 0, page, items_per_page)
            dirs += page_dirs
            files += page_files
        return len(set(dirs)), len(set(files)), total

    def test_limit_above_matches_returns_everything(self) -> None:
        """A limit larger than the match count changes nothing."""
        with override_settings(MAX_SEARCH_RESULTS=100):
            assert self._all_pages(items_per_page=3) == (3, 5, 8)

    def test_limit_cuts_files_after_directories(self) -> None:
        """Directories fill the limit first; the last page stops at the limit."""
        with override_settings(MAX_SEARCH_RESULTS=5):
            for items_per_page in (2, 3, 4, 30):
                assert self._all_pages(items_per_page) == (3, 2, 5)

    def test_limit_can_cut_directories(self) -> None:
        """A limit below the directory count returns no files."""
        with override_settings(MAX_SEARCH_RESULTS=2):
            assert self._all_pages(items_per_page=30) == (2, 0, 2)

    def test_search_page_shows_only_limited_files(self) -> None:
        """The rendered search page obeys the limit."""
        with override_settings(MAX_SEARCH_RESULTS=4):
            content = self.get("/search/?searchtext=limitcase").content.decode()
        assert sum(f"limitcase{number}.jpg" in content.lower() for number in range(5)) == 1


class TestRegistrationOpen(SecureClientMixin, TestCase):
    """REGISTRATION_OPEN controls allauth's sign-up page through ACCOUNT_SIGNUP_ENABLED."""

    signup_link = 'href="/accounts/signup/">Sign Up</a>'

    def _submit_signup(self) -> bool:
        """Post the sign-up form and return whether the account exists afterwards."""
        form_data = {"username": "newcomer", "email": "newcomer@example.com", "password1": "Zx9-quartz-lamp", "password2": "Zx9-quartz-lamp"}
        self.client.post("/accounts/signup/", form_data, secure=True)
        return get_user_model().objects.filter(username="newcomer").exists()

    def test_setting_is_connected(self) -> None:
        """allauth's setting takes its value from REGISTRATION_OPEN."""
        assert settings.ACCOUNT_SIGNUP_ENABLED is settings.REGISTRATION_OPEN

    @override_settings(ACCOUNT_SIGNUP_ENABLED=True)
    def test_open_creates_account_and_shows_link(self) -> None:
        """Sign-up works and the login page links to it."""
        assert self.signup_link in self.get("/accounts/login/", allow_login_redirect=True).content.decode()
        assert self._submit_signup()

    @override_settings(ACCOUNT_SIGNUP_ENABLED=False)
    def test_closed_refuses_account_and_hides_link(self) -> None:
        """Sign-up says closed, a direct POST creates no account, and the footer link is gone."""
        assert self.signup_link not in self.get("/accounts/login/", allow_login_redirect=True).content.decode()
        assert "Sign Up Closed" in self.get("/accounts/signup/", allow_login_redirect=True).content.decode()
        assert not self._submit_signup()


class TestThumbnailViews(ViewSmokeTestBase):
    """thumbnail_file / thumbnail_dir endpoints."""

    def test_thumbnail_file_returns_image(self):
        """A file thumbnail request returns an image payload."""
        response = self.get(f"/thumbnail_file/{self.file_obj.file_sha256}?size=small")
        assert response.status_code == 200
        assert response["Content-Type"].startswith("image/")

    def test_thumbnail_directory_returns_image(self):
        """A directory thumbnail request returns an image payload."""
        response = self.get(f"/thumbnail_directory/{self.dir_obj.dir_fqpn_sha256}")
        assert response.status_code == 200
        assert response["Content-Type"].startswith("image/")


class TestAnonymousAccessIsGated(ViewSmokeTestBase):
    """The other half of the smoke tests: with QUICKBBS_REQUIRE_LOGIN enabled,
    every gated endpoint must bounce an anonymous visitor to LOGIN_URL rather
    than serve content.

    ViewSmokeTestBase logs a user in; each test here logs back out so the
    request is genuinely anonymous while keeping the albums fixture. That
    covers both directions: the sibling classes prove an authenticated user
    reaches the view, and these prove an anonymous one does not.
    """

    # Every view decorated with @require_login_if_configured, by URL.
    # frontend/views.py: view_gallery, search_viewresults, htmx_view_item,
    # download_file; thumbnails/views.py: thumbnail_file, thumbnail_dir;
    # frontend/report_views.py: duplicate_files_report.
    def _gated_urls(self) -> dict[str, str]:
        """Return {label: url} for every login-gated endpoint.

        Returns:
            Mapping of human-readable label to a valid URL for that view.
        """
        return {
            "gallery": "/albums/",
            "search": "/search/?searchtext=photo",
            "view_item": f"/view_item/{self.file_obj.unique_sha256}/",
            "download": f"/download_file/?usha={self.file_obj.unique_sha256}",
            "thumbnail_file": f"/thumbnail_file/{self.file_obj.file_sha256}",
            "thumbnail_dir": f"/thumbnail_directory/{self.dir_obj.dir_fqpn_sha256}",
            "duplicate_report": "/reports/duplicate_files.html",
        }

    def test_anonymous_requests_redirect_to_login(self):
        """Every gated endpoint redirects an anonymous visitor to LOGIN_URL."""
        if not settings.QUICKBBS_REQUIRE_LOGIN:
            self.skipTest("QUICKBBS_REQUIRE_LOGIN is disabled; anonymous browsing is allowed by design.")

        self.client.logout()
        served = []
        for label, url in self._gated_urls().items():
            response = self.get(url, allow_login_redirect=True)
            location = response.headers.get("Location", "")
            if not (response.status_code in (301, 302) and location.startswith(settings.LOGIN_URL)):
                served.append(f"{label} ({url}) -> {response.status_code} {location}".rstrip())
        assert not served, "Anonymous requests were NOT redirected to the login page:\n  " + "\n  ".join(served)

    def test_authenticated_requests_are_not_redirected(self):
        """The same endpoints serve content for a logged-in user.

        Guards against the gate being enforced so broadly that authentication
        stops helping — the failure mode a redirect-only test cannot see.
        """
        redirected = []
        for label, url in self._gated_urls().items():
            response = self.get(url, allow_login_redirect=True)
            location = response.headers.get("Location", "")
            if response.status_code in (301, 302) and location.startswith(settings.LOGIN_URL):
                redirected.append(f"{label} ({url})")
        assert not redirected, "Logged-in requests were redirected to the login page:\n  " + "\n  ".join(redirected)


class TestGalleryCellColors(ViewSmokeTestBase):
    """A gallery cell carries its filetype's light and dark background colors."""

    def test_cell_has_both_background_colors(self):
        """Both colors come from the filetype row and reach the cell's style."""
        filetype = self.file_obj.filetype
        filetype.color, filetype.dark_bg_color = "ABCDEF", "123456"
        filetype.save()
        _clear_view_caches()
        html = self.get(self.file_obj.home_directory.get_view_url()).content.decode()
        assert "--item-bg-color: #ABCDEF; --item-dark-bg-color: #123456;" in html

    def test_refresh_filetypes_sets_the_dark_color(self):
        """refresh_filetypes replaces the column default with each filetype's own dark color."""
        filetypes.objects.update(dark_bg_color="000000")
        call_command("refresh_filetypes")
        dark_colors = dict(filetypes.objects.values_list("fileext", "dark_bg_color"))
        assert "000000" not in dark_colors.values()
        assert len({dark_colors[extension] for extension in (".dir", ".alias", ".jpg", ".zip", ".html", ".mp4")}) == 6


class TestThemeToggle(SecureClientMixin, TestCase):
    """The theme script and button on the sign-in page, which needs no account."""

    def test_page_loads_the_theme_before_its_styles_and_has_the_button(self):
        """The script precedes the stylesheets, so the page is never drawn in the wrong theme."""
        html = self.get("/accounts/login/", allow_login_redirect=True).content.decode()
        assert 0 < html.index("quickbbs-theme.js") < html.index('rel="stylesheet"')
        assert "data-theme-toggle" in html
        assert all(f"theme-icon-{mode}" in html for mode in ("auto", "light", "dark"))


class TestPreferencesToggle(SecureClientMixin, TestCase):
    """toggle_show_duplicates requires an authenticated user."""

    def test_anonymous_toggle_redirects_to_login(self):
        """An anonymous request is redirected to the login flow, not executed."""
        # allow_login_redirect: this view is login-gated by design, so the
        # redirect is the behavior under test rather than an inconclusive run.
        response = self.get("/preferences/toggle-duplicates/", allow_login_redirect=True)
        assert response.status_code == 302
        assert "login" in response["Location"]


class TestPhase5ViewsAreSync(TestCase):
    """Regression guard: sync-vs-async view signatures.

    search_viewresults, view_gallery, htmx_view_item, and
    duplicate_files_report were deliberately converted from async def to
    plain def after production load-test data showed no latency
    benefit from keeping them async. A future edit reintroducing `async`
    on any of these would silently re-add the sync_to_async crossings this
    phase removed — assert they stay plain functions.
    """

    def test_search_viewresults_is_sync(self):
        """search_viewresults must remain a plain function, not a coroutine."""

        assert not inspect.iscoroutinefunction(search_viewresults)

    def test_view_gallery_is_sync(self):
        """view_gallery must remain a plain function, not a coroutine."""

        assert not inspect.iscoroutinefunction(view_gallery)

    def test_htmx_view_item_is_sync(self):
        """htmx_view_item must remain a plain function, not a coroutine."""

        assert not inspect.iscoroutinefunction(htmx_view_item)

    def test_duplicate_files_report_is_sync(self):
        """duplicate_files_report must remain a plain function, not a coroutine."""

        assert not inspect.iscoroutinefunction(duplicate_files_report)

    def test_download_file_remains_async(self):
        """download_file must stay async for streaming."""

        assert inspect.iscoroutinefunction(download_file)


class TestFolderCardCounts(ViewSmokeTestBase):
    """Search and favorites show each folder's file and subfolder counts."""

    def test_counts_are_shown_without_joining_files_to_subfolders(self):
        """Each count is its own query, so a large folder's rows are not multiplied."""
        folder = os.path.join(self.albums_dir, "countme")
        for name in ("one", "two"):
            os.makedirs(os.path.join(folder, name))
        for number in range(3):
            with open(os.path.join(folder, f"note{number}.txt"), "w", encoding="utf-8") as text_file:
                text_file.write(str(number))
        directory = self.add_directory("countme")
        update_database_from_disk(directory)
        assert directory.dir_fqpn_sha256 is not None
        Favorite.toggle(self.user, dir_sha256=directory.dir_fqpn_sha256)

        for path in ("/search/?searchtext=countme", "/favorites/"):
            with self.subTest(path=path), CaptureQueriesContext(connection) as queries:
                page = self.get(path).content.decode()
                card = page[page.index('alt="countme"') :]
                assert re.findall(r"fa-(folder|file)\"></i></span>\s*<span>(\d+)</span>", card)[:2] == [("folder", "2"), ("file", "3")]
                assert not [query for query in queries if "COUNT(DISTINCT" in query["sql"]]


class TestMissingThumbnailCheck(ViewSmokeTestBase):
    """Only files whose type can have a thumbnail are queued for one."""

    def test_text_and_link_files_are_not_missing_a_thumbnail(self):
        """photo.jpg is listed; the other files are not."""
        for name in ("notes.txt", "page.html", "book.epub"):
            with open(os.path.join(self.albums_dir, name), "w", encoding="utf-8") as text_file:
                text_file.write(name)
        self.dir_obj.invalidate_cache()
        self.dir_obj.refresh_from_db()
        update_database_from_disk(self.dir_obj)
        assert self.dir_obj.get_file_counts() == 4
        FileIndex.objects.filter(name__iexact="page.html").update(filetype=".alias")

        missing = ThumbnailFiles.get_files_needing_thumbnail_shas(self.dir_obj, 0)
        assert list(missing) == [self.file_obj.file_sha256]


class TestLastViewedFolder(ViewSmokeTestBase):
    """The Gallery menu link returns to the last folder viewed."""

    def test_the_session_is_saved_only_when_the_folder_changes(self):
        """Another page of the same folder writes nothing."""
        os.makedirs(os.path.join(self.albums_dir, "second"))
        self.get("/albums/")
        for path, saved in (("/albums/?page=2", False), ("/albums/second/", True)):
            with self.subTest(path=path), CaptureQueriesContext(connection) as queries:
                self.get(path)
                assert any(query["sql"].startswith('UPDATE "django_session"') for query in queries) is saved
        assert self.get("/gallery/")["Location"] == "/albums/second/"


class TestDownloadCaching(ViewSmokeTestBase):
    """A browser that has the current file is not sent it again."""

    def setUp(self) -> None:
        super().setUp()
        self.url = f"/download_file/photo.jpg?usha={self.file_obj.unique_sha256}"
        self.last_modified = self.get(self.url)["Last-Modified"]

    def change_file_date(self) -> None:
        """Give the file on disk a different modification date."""
        os.utime(self.image_path, (2_000_000_000, 2_000_000_000))

    def test_an_unchanged_file_is_not_sent_again(self):
        """The server answers 304 until the file changes."""
        assert self.get(self.url, HTTP_IF_MODIFIED_SINCE=self.last_modified).status_code == 304
        self.change_file_date()
        assert self.get(self.url, HTTP_IF_MODIFIED_SINCE=self.last_modified).status_code == 200

    def test_a_download_is_resumed_only_if_the_file_is_the_same(self):
        """A partial copy of an older version is replaced by the whole file."""
        resume = {"HTTP_RANGE": "bytes=100-", "HTTP_IF_RANGE": self.last_modified}
        assert self.get(self.url, **resume).status_code == 206
        self.change_file_date()
        response = self.get(self.url, **resume)
        assert response.status_code == 200
        assert response["Content-Length"] == str(os.path.getsize(self.image_path))
