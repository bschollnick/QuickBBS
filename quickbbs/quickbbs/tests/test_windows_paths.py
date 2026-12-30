"""Web addresses and searches when the disk separator is a backslash, as on Windows."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from unittest.mock import patch

import pytest
from django.test import override_settings

from frontend.utilities import convert_to_webpath, return_breadcrumbs, webpaths_cache
from frontend.views import create_search_regex_pattern
from quickbbs.directoryindex import DirectoryIndex

pytestmark = pytest.mark.api

STORED = "c:\\quickbbs\\albums\\cats\\my kittens\\"


@pytest.fixture(autouse=True)
def fixture_windows() -> Iterator[None]:
    """Use the Windows separator and an albums path with a drive letter."""
    webpaths_cache.clear()
    with override_settings(ALBUMS_PATH="C:\\QuickBBS"), patch.object(os, "sep", "\\"), patch.object(DirectoryIndex, "_albums_prefix", None):
        yield
    webpaths_cache.clear()


def test_folder_addresses() -> None:
    """Folder and next/previous addresses hold no part of the disk path."""
    assert DirectoryIndex(pk=1, fqpndirectory=STORED).get_view_url() == "/albums/cats/my%20kittens/"
    assert DirectoryIndex._make_sibling_link(STORED) == {  # pylint: disable=protected-access
        "url": "/albums/cats/my%20kittens",
        "name": "my kittens",
    }


def test_item_page_address_and_breadcrumbs() -> None:
    """Each folder has its own breadcrumb."""
    webpath = convert_to_webpath(STORED)
    assert webpath == "/albums/cats/my kittens/"
    assert [crumb["name"] for crumb in return_breadcrumbs(webpath)] == ["albums", "cats", "my kittens"]


def test_search_text() -> None:
    """Several words are searched for; a path is not."""
    pattern = create_search_regex_pattern("my kittens")
    assert re.search(pattern, "my_kittens")
    assert create_search_regex_pattern("cats\\my") == ""
