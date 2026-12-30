"""Tests for the addresses, titles and message colors that page templates build.

All tests use Django's TestCase, against the test database.
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.contrib import messages
from django.contrib.messages.storage.base import Message
from django.template.loader import render_to_string
from django.test import Client, TestCase, override_settings

from frontend.tests.test_views import ViewSmokeTestBase, _clear_view_caches
from quickbbs.models import FileIndex

pytestmark = pytest.mark.web


class TestSortDropdown(ViewSmokeTestBase):
    """A new sort order replaces the one in the page's address."""

    def test_the_requested_address_has_no_sort_or_page(self) -> None:
        """The dropdown adds one of each; what else the address holds is kept."""
        item = f"/view_item/{self.file_obj.unique_sha256}/"
        for path, expected in (
            ("/albums/?sort=1&page=1", "/albums/"),
            ("/albums/?view=favorites&sort=1&page=1", "/albums/?view=favorites"),
            ("/favorites/?sort=1&page=1", "/favorites/"),
            ("/search/?searchtext=photo&sort=1&page=1", "/search/?searchtext=photo"),
            (f"{item}?sort=1&page=1&sort=2", item),
        ):
            with self.subTest(path=path):
                dropdown = re.search(r'<select name="sort"[^>]*>', self.get(path).content.decode())
                assert dropdown is not None
                address = re.search(r'hx-get="([^"]*)"', dropdown.group(0))
                assert address is not None
                assert unescape(address.group(1)) == expected
                assert 'hx-include="closest form"' in dropdown.group(0)


class TestItemPageLinks(ViewSmokeTestBase):
    """Addresses the item page builds from the file."""

    def test_page_buttons_open_without_a_redirect(self) -> None:
        """First and Last go straight to the item."""
        page = self.get(f"/view_item/{self.file_obj.unique_sha256}/").content.decode()
        links = re.findall(r'<a href="([^"]+)"[^>]*title="(?:First|Last) Page"', page)
        assert len(links) == 2
        for link in links:
            assert self.get(unescape(link)).status_code == 200

    def test_pdf_link_keeps_special_characters_in_the_name(self) -> None:
        """The viewer receives the whole download address."""
        FileIndex.objects.filter(pk=self.file_obj.pk).update(name="a #1? 50%.pdf", filetype=".pdf")
        _clear_view_caches()
        page = self.get(f"/view_item/{self.file_obj.unique_sha256}/").content.decode()
        link = re.search(r'href="(/resources/javascript/pdfjs/web/viewer\.html[^"]*)"', page)
        assert link is not None
        self.file_obj.refresh_from_db()
        assert parse_qs(urlsplit(unescape(link.group(1))).query)["file"] == [self.file_obj.get_download_url()]


class TestSearchAddress(ViewSmokeTestBase):
    """The address and title of a search page."""

    SEARCH_TEXT = "a & b #1 + 50%"

    def test_the_search_address_holds_the_text(self) -> None:
        """The form puts its text in the address, and the response lets HTMX update the address."""
        response = self.get(f"/search/?{urlencode({'searchtext': self.SEARCH_TEXT})}", HTTP_HX_REQUEST="true")
        page = response.content.decode()
        form = re.search(r'<form method="get" action="/search/".*?</form>', page, flags=re.DOTALL)
        assert form is not None
        assert "csrfmiddlewaretoken" not in form.group(0)
        assert f'value="{self.SEARCH_TEXT.replace("&", "&amp;")}"' in form.group(0)
        assert "HX-Replace-Url" not in response

    def test_the_title_is_the_same_for_a_full_page_and_an_htmx_answer(self) -> None:
        """Both say what was searched for."""
        path = "/search/?searchtext=photo"
        for response in (self.get(path), self.get(path, HTTP_HX_REQUEST="true")):
            assert "<title>Searching for photo</title>" in response.content.decode()


@override_settings(QUICKBBS_REQUIRE_LOGIN=False)
class TestLoginReturnsToThePage(ViewSmokeTestBase):
    """Logging in from a page leads back to it."""

    PAGE = "/albums/?sort=1&page=1"

    def test_the_star_and_the_login_button_name_the_page(self) -> None:
        """The star takes the address from the browser; the button has it in its link."""
        self.client = Client()
        page = self.get(self.PAGE).content.decode()
        star = re.search(r"<button[^>]*favorite-star-disabled[^>]*>", page)
        assert star is not None
        assert "/accounts/login/?next=' + encodeURIComponent(window.location.pathname" in star.group(0)
        button = re.search(r'<a class="button is-primary" href="(/accounts/login/[^"]*)"', page)
        assert button is not None
        assert parse_qs(urlsplit(unescape(button.group(1))).query)["next"] == [self.PAGE]

    def test_login_opens_that_page(self) -> None:
        """The login page follows the address."""
        self.client = Client()
        address = f"/accounts/login/?{urlencode({'next': self.PAGE})}"
        response = self.client.post(address, {"login": "smoketester", "password": "pw"}, secure=True)
        assert response.status_code == 302
        assert response["Location"] == self.PAGE


class TestDownloadedHtmlFile(ViewSmokeTestBase):
    """An HTML file opened from its download address."""

    def test_only_an_html_file_is_sandboxed(self) -> None:
        """The browser is told to run no scripts in it, also when it asks for part of the file."""
        address = f"/download_file/?usha={self.file_obj.unique_sha256}"
        assert "Content-Security-Policy" not in self.get(address)
        FileIndex.objects.filter(pk=self.file_obj.pk).update(filetype=".html")
        _clear_view_caches()
        for response in (self.get(address), self.get(address, HTTP_RANGE="bytes=0-9")):
            assert response["Content-Type"] == "text/html"
            policy = response["Content-Security-Policy"].split()
            assert policy[0] == "sandbox"
            assert "allow-scripts" not in policy
            assert "allow-same-origin" not in policy


class TestScreenReaderText(ViewSmokeTestBase):
    """Text that a screen reader needs and the screen does not show."""

    def test_language_picture_and_new_tab_link(self) -> None:
        """The page names its language, the picture its file, and the icon its action."""
        gallery = self.get("/albums/").content.decode()
        assert '<html lang="en">' in gallery
        assert f'aria-label="Open {self.file_obj.name} in a new tab"' in gallery
        item = self.get(f"/view_item/{self.file_obj.unique_sha256}/").content.decode()
        picture = re.search(r'<img id="display_image"[^>]*>', item)
        assert picture is not None
        assert f'alt="{self.file_obj.name}"' in picture.group(0)


class TestAccountMessages(TestCase):
    """Messages on the login and account pages."""

    def test_each_level_has_a_bulma_color(self) -> None:
        """Bulma's name for the error color is danger."""
        for level, color in ((messages.ERROR, "is-danger"), (messages.WARNING, "is-warning"), (messages.SUCCESS, "is-success")):
            with self.subTest(level=level):
                page = render_to_string("allauth/layouts/base.html", {"messages": [Message(level, "Text")]}, using="Django")
                assert f'class="notification {color}"' in page
