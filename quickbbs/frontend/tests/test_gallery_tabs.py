"""Tests for the View All and Favorites tabs of a gallery page, and the order they share.

All tests use Django's TestCase, against the test database.
"""

from __future__ import annotations

import os
import re
import shutil

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client

from frontend.tests.test_views import ViewSmokeTestBase
from quickbbs.models import DirectoryIndex, Favorite, FileIndex

pytestmark = pytest.mark.web

FOLDER_COUNT = settings.GALLERY_ITEMS_PER_PAGE + 5


class TestGalleryTabs(ViewSmokeTestBase):
    """The two tabs of an albums root with more folders than fit on one page."""

    FAVORITES_URL = "/albums/?view=favorites"

    def setUp(self) -> None:
        super().setUp()
        self.names = [f"folder{number:02}" for number in range(FOLDER_COUNT)]
        for name in self.names:
            os.makedirs(os.path.join(self.albums_dir, name))
        DirectoryIndex.objects.filter(pk=self.dir_obj.pk).update(cache_invalidated=True)
        self.page("/albums/")

    def page(self, path: str) -> str:
        """Return the HTML of a page that loads."""
        response = self.get(path, follow=True)
        assert response.status_code == 200, path
        return response.content.decode()

    def folders(self, path: str) -> list[str]:
        """Return the names of the folders a gallery page lists, in order."""
        return [name.lower() for name in re.findall(r'alt="(folder\d\d)"', self.page(path), flags=re.IGNORECASE)]

    def star(self, *names: str) -> None:
        """Favorite folders of the albums root for the logged-in user."""
        for name in names:
            Favorite.toggle(self.user, dir_sha256=self.folder(name).dir_fqpn_sha256)

    def folder(self, name: str) -> DirectoryIndex:
        """Return the record of a folder in the albums root."""
        return DirectoryIndex.objects.get(fqpndirectory__endswith=f"/{name}/")

    def test_starred_folders_keep_their_place(self) -> None:
        """The listing is the same before and after starring; only the stars change."""
        before = self.folders("/albums/?page=1") + self.folders("/albums/?page=2")
        assert before == self.names
        self.star(self.names[-1], self.names[3])
        assert self.folders("/albums/?page=1") + self.folders("/albums/?page=2") == before
        assert self.page("/albums/?page=2").count(" is-favorited") == 1

    def test_go_up_opens_the_page_that_lists_the_folder(self) -> None:
        """True for starred folders and for the folders on either side of a page boundary."""
        self.star(self.names[-1], self.names[-2])
        for name in (self.names[-1], self.names[0], self.names[settings.GALLERY_ITEMS_PER_PAGE - 1], self.names[settings.GALLERY_ITEMS_PER_PAGE]):
            with self.subTest(name=name):
                up_url = re.search(r'href="([^"]+)"[^>]*title="Go Up"', self.page(f"/albums/{name}"))
                assert up_url is not None
                assert name in self.folders(up_url[1].replace("&amp;", "&"))

    def test_lists_only_this_users_favorites(self) -> None:
        """Favorites of another user are left out."""
        self.star(self.names[7], self.names[2])
        Favorite.toggle(self.user, file_sha256=self.file_obj.unique_sha256)
        other_user = get_user_model().objects.create_user(username="other", password="other-password")
        Favorite.toggle(other_user, dir_sha256=self.folder(self.names[5]).dir_fqpn_sha256)

        assert self.folders(self.FAVORITES_URL) == [self.names[2], self.names[7]]
        assert self.page(self.FAVORITES_URL).count(" is-favorited") == 3

    def test_lists_favorites_at_every_depth_below_the_folder(self) -> None:
        """The folder itself, and a neighbor whose name starts the same, are left out."""
        parent = self.names[0]
        for path in (f"{parent}/folder99/folder98", f"{parent}0/folder97"):
            os.makedirs(os.path.join(self.albums_dir, path))
            _, added = DirectoryIndex.add_directory(os.path.join(self.albums_dir, path) + "/")
            assert added is not None
        shutil.copyfile(os.path.join(self.albums_dir, "photo.jpg"), os.path.join(self.albums_dir, parent, "folder99", "inner.jpg"))
        self.page(f"/albums/{parent}/folder99")
        inner_file = FileIndex.objects.get(home_directory=self.folder("folder99"))
        self.star(parent, "folder99", "folder98", "folder97")
        Favorite.toggle(self.user, file_sha256=inner_file.unique_sha256)
        Favorite.toggle(self.user, file_sha256=self.file_obj.unique_sha256)

        for path, names, file_count in (
            ("/albums/", {parent, "folder99", "folder98", "folder97"}, 2),
            (f"/albums/{parent}", {"folder99", "folder98"}, 1),
            (f"/albums/{parent}/folder99", {"folder98"}, 1),
            (f"/albums/{parent}/folder99/folder98", set(), 0),
        ):
            with self.subTest(path=path):
                folders = self.folders(f"{path}?view=favorites")
                assert set(folders) == names
                assert len(folders) == len(names)
                assert len(re.findall(r'alt="[^"]+\.jpg"', self.page(f"{path}?view=favorites"), flags=re.IGNORECASE)) == file_count

    def test_pages_hold_the_usual_number_of_items_and_keep_the_tab(self) -> None:
        """Page links, the page selector and the sort order stay in the favorites tab."""
        self.star(*self.names)
        assert self.folders(self.FAVORITES_URL) == self.names[: settings.GALLERY_ITEMS_PER_PAGE]
        assert self.folders(f"{self.FAVORITES_URL}&page=2") == self.names[settings.GALLERY_ITEMS_PER_PAGE :]
        page = self.page(self.FAVORITES_URL).replace("&amp;", "&")
        for title in ("First Page", "Next Page", "Last Page"):
            link = re.search(rf'<a href="([^"]+)"[^>]*title="{title}"', page)
            assert link is not None, title
            assert "view=favorites" in link[1], title
        assert 'hx-get="/albums/?view=favorites"' in page

    def test_the_open_tab_is_marked(self) -> None:
        """Each address marks its own tab."""
        for path, label in (("/albums/", "View All"), (self.FAVORITES_URL, "Favorites")):
            with self.subTest(path=path):
                assert re.findall(r'aria-current="page">([^<]+)</a>', self.page(path)) == [label]

    def test_no_favorites_shows_a_message(self) -> None:
        """An empty tab says how to add a favorite."""
        assert "You have no favorites in this folder or its subfolders" in self.page(self.FAVORITES_URL)
        assert "You have no favorites in this folder" not in self.page("/albums/")

    def test_an_anonymous_visitor_has_no_tabs(self) -> None:
        """The favorites address shows the full listing."""
        self.client = Client()
        page = self.page(self.FAVORITES_URL)
        assert "gallery-view-tabs" not in page
        assert self.folders(self.FAVORITES_URL) == self.names[: settings.GALLERY_ITEMS_PER_PAGE]

    def test_a_hidden_duplicate_opens_at_the_position_of_the_shown_copy(self) -> None:
        """Both copies have the same position, neighbors and Go Up page."""
        source = os.path.join(self.albums_dir, "photo.jpg")
        for name in ("aaa.txt", "zzz.txt"):
            with open(os.path.join(self.albums_dir, name), "w", encoding="utf-8") as text_file:
                text_file.write(name)
        shutil.copyfile(source, os.path.join(self.albums_dir, "photo2.jpg"))
        DirectoryIndex.objects.filter(pk=self.dir_obj.pk).update(cache_invalidated=True)
        self.page("/albums/")
        contexts = []
        for entry in FileIndex.objects.filter(home_directory=self.dir_obj, file_sha256=self.file_obj.file_sha256):
            page = self.page(f"/view_item/{entry.unique_sha256}/")
            position = re.search(r'<div class="page-display">\s*<span[^>]*>(\d+)</span>\s*</div>\s*<p[^>]*>of (\d+)', page)
            assert position is not None
            contexts.append((position.groups(), re.findall(r'<a href="([^"]+)"[^>]*title="(?:Next|Previous) Page"', page)))
        assert len(contexts) == 2
        assert contexts[0] == contexts[1]
        assert contexts[0][0] == ("2", "3")


class TestMenuNames(ViewSmokeTestBase):
    """The page of favorites from every folder is named All Favorites."""

    def test_the_page_and_both_menus_say_all_favorites(self) -> None:
        """The name is in the menu bar, the user menu, and the page's own title."""
        page = self.get("/favorites/").content.decode()
        assert page.count("All Favorites") >= 3
        assert "My Favorites" not in page
