"""Pure-function unit tests for frontend/serve_up.py — no DB, no Django Client."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from typing import ClassVar
from unittest.mock import patch

import pytest
from django.http import HttpResponse, StreamingHttpResponse
from django.test import AsyncRequestFactory, RequestFactory, SimpleTestCase

from frontend.serve_up import (
    _safe_join,
    build_ranged_response,
)
from quickbbs.file_streaming import FILE_CHUNK_SIZE

pytestmark = pytest.mark.api


class TestSafeJoin(SimpleTestCase):
    """Tests for _safe_join — path-traversal guard."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.temp_dir, "sub"), exist_ok=True)
        with open(os.path.join(self.temp_dir, "sub", "file.txt"), "w", encoding="utf-8") as f:
            f.write("hello")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_plain_relative_path_resolves(self):
        """A simple relative path under base resolves to the joined path."""
        result = _safe_join(self.temp_dir, "sub/file.txt")
        assert result == os.path.realpath(os.path.join(self.temp_dir, "sub", "file.txt"))

    def test_traversal_outside_base_returns_none(self):
        """A '../' sequence that escapes base returns None."""
        result = _safe_join(self.temp_dir, "../../../../etc/passwd")
        assert result is None

    def test_traversal_within_base_resolves(self):
        """A '../' sequence that stays inside base still resolves normally."""
        result = _safe_join(self.temp_dir, "sub/../sub/file.txt")
        assert result == os.path.realpath(os.path.join(self.temp_dir, "sub", "file.txt"))

    def test_absolute_paths_are_refused_before_the_disk_is_read(self):
        """Windows contacts the server when "//server/share" is looked up."""
        with patch("frontend.serve_up.os.path.realpath") as realpath:
            for path in ("//server/share/x.css", "/etc/passwd", "\\\\server\\share\\x.css", "C:/Windows/win.ini", "c:x.css"):
                assert _safe_join(self.temp_dir, path) is None
        realpath.assert_not_called()

    def test_base_itself_resolves(self):
        """An empty relative path resolves to base itself."""
        result = _safe_join(self.temp_dir, "")
        assert result == os.path.realpath(self.temp_dir)


class TestRangedResponse(SimpleTestCase):
    """File downloads: the bytes sent and the filename, for whole files and ranges."""

    # Filename -> the Content-Disposition header it is sent with.
    FILENAMES: ClassVar[dict[str, str]] = {
        "photo.mp4": 'inline; filename="photo.mp4"',
        'Kim_"Call".mp4': r'inline; filename="Kim_\"Call\".mp4"',
        "100%_a.mp4": 'inline; filename="100%_a.mp4"',
        "Caf\u00e9.mp4": "inline; filename*=utf-8''Caf%C3%A9.mp4",
        "Cat_\U0001f92a.mp4": "inline; filename*=utf-8''Cat_%F0%9F%A4%AA.mp4",
        "a;b\r\nX-Header: 1.mp4": 'inline; filename="a_bX-Header: 1.mp4"',
    }

    # A WSGI server's requests; the subclass below repeats every test with an ASGI server's.
    request_factory: ClassVar[type[RequestFactory | AsyncRequestFactory]] = RequestFactory

    def setUp(self) -> None:
        """Write a file longer than two read chunks, so a range can cross a chunk boundary."""
        self.data = bytes(number % 251 for number in range(FILE_CHUNK_SIZE * 2 + 100))
        handle, self.path = tempfile.mkstemp()
        self.addCleanup(os.remove, self.path)
        with os.fdopen(handle, "wb") as binary_file:
            binary_file.write(self.data)

    def respond(self, filename: str, range_header: str = "") -> StreamingHttpResponse:
        """Return the response for one request, with or without a Range."""
        response = build_ranged_response(
            request=self.request_factory().get("/", headers={"Range": range_header} if range_header else None),
            path=self.path,
            file_stat=os.stat(self.path),
            content_type="video/mp4",
            filename=filename,
            expiration=300,
        )
        assert isinstance(response, StreamingHttpResponse)
        return response

    @staticmethod
    def body(response: StreamingHttpResponse) -> bytes:
        """Return every byte the response streams, read the way its server reads it."""
        if not response.is_async:
            return b"".join(response)

        async def collect() -> bytes:
            return b"".join([chunk async for chunk in response])

        return asyncio.run(collect())

    def test_ranges_send_the_right_bytes_for_every_filename(self) -> None:
        """Status, range headers and bytes do not depend on the filename."""
        size = len(self.data)
        ranges = {
            "bytes=0-": (0, size),
            "bytes=0-0": (0, 1),
            "bytes=0-1": (0, 2),
            "bytes=100-199": (100, 200),
            f"bytes={FILE_CHUNK_SIZE - 10}-{FILE_CHUNK_SIZE + 9}": (FILE_CHUNK_SIZE - 10, FILE_CHUNK_SIZE + 10),
            "bytes=-50": (size - 50, size),
        }
        for filename in self.FILENAMES:
            for range_header, (start, stop) in ranges.items():
                with self.subTest(filename=filename, range=range_header):
                    response = self.respond(filename, range_header)
                    assert response.status_code == 206
                    assert response["Accept-Ranges"] == "bytes"
                    assert response["Content-Range"] == f"bytes {start}-{stop - 1}/{size}"
                    assert response["Content-Length"] == str(stop - start)
                    assert self.body(response) == self.data[start:stop]

    def test_no_range_sends_the_whole_file_for_every_filename(self) -> None:
        """A request without a Range gets a 200 that offers range support."""
        for filename in self.FILENAMES:
            with self.subTest(filename=filename):
                response = self.respond(filename)
                assert response.status_code == 200
                assert response["Accept-Ranges"] == "bytes"
                assert "Content-Range" not in response
                assert response["Content-Length"] == str(len(self.data))
                assert self.body(response) == self.data

    def test_a_range_past_the_end_is_refused(self) -> None:
        """A 416 gives the file's size, no content, and no lifetime for a browser to keep it."""
        response = build_ranged_response(
            request=self.request_factory().get("/", headers={"Range": f"bytes={len(self.data)}-"}),
            path=self.path,
            file_stat=os.stat(self.path),
            content_type="video/mp4",
            filename="photo.mp4",
            expiration=300,
        )
        assert isinstance(response, HttpResponse)
        assert response.status_code == 416
        assert response["Content-Range"] == f"bytes */{len(self.data)}"
        assert response.content == b""
        assert "Cache-Control" not in response

    def test_consecutive_ranges_make_the_whole_file(self) -> None:
        """A resumed download has no gap or overlap where the ranges meet."""
        middle = FILE_CHUNK_SIZE + 7
        first = self.body(self.respond("photo.mp4", f"bytes=0-{middle - 1}"))
        second = self.body(self.respond("photo.mp4", f"bytes={middle}-"))
        assert first + second == self.data

    def test_filename_header_is_valid_for_every_filename(self) -> None:
        """Quotes are escaped and other alphabets are encoded, in whole and ranged responses."""
        for filename, header in self.FILENAMES.items():
            for range_header in ("", "bytes=0-1"):
                with self.subTest(filename=filename, range=range_header):
                    assert self.respond(filename, range_header)["Content-Disposition"] == header

    def test_the_stream_matches_the_server(self) -> None:
        """Django holds the whole file in memory when it does not."""
        assert self.respond("photo.mp4").is_async is (self.request_factory is AsyncRequestFactory)


class TestRangedResponseUnderAsgi(TestRangedResponse):
    """The same responses for an ASGI server's requests."""

    request_factory = AsyncRequestFactory
