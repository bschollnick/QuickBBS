"""Tests for the icon that filetypes.send_thumbnail() sends."""

from __future__ import annotations

import pytest
from django.test import TestCase

from filetypes.models import filetypes, get_ftype_dict

pytestmark = pytest.mark.api


class TestSendThumbnail(TestCase):
    """The body and content type of the icon response."""

    def test_type_without_an_icon_sends_the_fallback_icon(self) -> None:
        """Images and PDFs store no icon, so they are sent the .none icon."""
        fallback_icon = bytes(filetypes.return_filetype(".none").thumbnail or b"")
        assert fallback_icon
        for extension in (".jpg", ".pdf"):
            with self.subTest(extension=extension):
                response = filetypes.return_filetype(extension).send_thumbnail()
                assert b"".join(response.streaming_content) == fallback_icon
                assert response["Content-Type"] == "image/png"

    def test_content_type_is_that_of_the_icon(self) -> None:
        """Every type is sent as the image format its icon is stored in."""
        signatures = {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8", "image/gif": b"GIF8"}
        for extension, filetype in get_ftype_dict().items():
            with self.subTest(extension=extension):
                response = filetype.send_thumbnail()
                assert b"".join(response.streaming_content).startswith(signatures[response["Content-Type"]])
