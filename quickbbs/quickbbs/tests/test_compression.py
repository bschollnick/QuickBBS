"""Tests for quickbbs.middleware.compression: which responses are compressed."""

from __future__ import annotations

import io

from django.http import FileResponse, HttpResponse, HttpResponseBase, StreamingHttpResponse
from django.test import RequestFactory, SimpleTestCase

from quickbbs.middleware import AsyncSafeCompressionMiddleware

BODY = b"QuickBBS gallery " * 500


def compress(response: HttpResponseBase) -> HttpResponseBase:
    """Return the response after the middleware has handled it for a client that accepts zstd."""
    request = RequestFactory().get("/", HTTP_ACCEPT_ENCODING="zstd, br, gzip")
    return AsyncSafeCompressionMiddleware(lambda _request: HttpResponse()).process_response(request, response)


class TestCompressedContentTypes(SimpleTestCase):
    """Only content types that shrink are compressed."""

    def test_text_types_are_compressed(self) -> None:
        """Pages, stylesheets, scripts, JSON, SVG and uncompressed fonts are compressed."""
        for content_type in (
            "text/html; charset=utf-8",
            "text/css",
            "Text/JavaScript",
            "application/json",
            "application/problem+json",
            "image/svg+xml",
            "font/ttf",
        ):
            with self.subTest(content_type=content_type):
                response = compress(HttpResponse(BODY, content_type=content_type))
                assert response["Content-Encoding"] == "zstd"

    def test_compressed_formats_are_left_alone(self) -> None:
        """Images, video, archives, PDFs, compressed fonts and unknown data are sent as they are."""
        for content_type in ("image/jpeg", "image/png", "video/mp4", "application/zip", "application/pdf", "font/woff2", "application/octet-stream"):
            with self.subTest(content_type=content_type):
                response = compress(HttpResponse(BODY, content_type=content_type))
                assert not response.has_header("Content-Encoding")

    def test_a_file_offering_byte_ranges_is_left_alone(self) -> None:
        """Its ranges count the file's own bytes, so a text file is sent as it is too."""
        response = StreamingHttpResponse(iter([BODY]), content_type="text/plain", headers={"Accept-Ranges": "bytes"})
        assert not compress(response).has_header("Content-Encoding")

    def test_a_thumbnail_keeps_its_length(self) -> None:
        """A streamed JPEG keeps Content-Length, and its bytes are unchanged."""
        response = compress(FileResponse(io.BytesIO(BODY), content_type="image/jpeg", filename="cover.jpg"))
        assert isinstance(response, FileResponse)
        assert response["Content-Length"] == str(len(BODY))
        assert response.getvalue() == BODY
