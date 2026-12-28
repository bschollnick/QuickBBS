"""Tests for which filetypes can have a thumbnail."""

from __future__ import annotations

import pytest
from django.test import TestCase

from filetypes.models import filetypes, get_ftype_dict

pytestmark = pytest.mark.api


class TestCanHaveThumbnail(TestCase):
    """filetypes.can_have_thumbnail and filetypes.thumbnail_extensions()."""

    def test_images_movies_and_pdfs_can(self) -> None:
        """These are the types a thumbnail is made from."""
        for extension in (".jpg", ".png", ".gif", ".mp4", ".pdf"):
            with self.subTest(extension=extension):
                assert filetypes.return_filetype(extension).can_have_thumbnail

    def test_other_types_cannot(self) -> None:
        """Generic types and links cannot, including .alias, which is also marked as an image."""
        for extension in (".txt", ".html", ".md", ".zip", ".mp3", ".link", ".alias", ".dir", ".none"):
            with self.subTest(extension=extension):
                assert not filetypes.return_filetype(extension).can_have_thumbnail

    def test_a_type_marked_generic_cannot(self) -> None:
        """The generic flag overrides the type flags."""
        assert not filetypes(fileext=".raw", is_image=True, generic=True).can_have_thumbnail

    def test_extensions_match_the_property(self) -> None:
        """thumbnail_extensions() lists exactly the types whose property is True."""
        expected = {extension for extension, filetype in get_ftype_dict().items() if filetype.can_have_thumbnail}
        assert set(filetypes.thumbnail_extensions()) == expected
        assert ".jpg" in expected
