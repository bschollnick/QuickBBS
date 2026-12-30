"""Tests for quickbbs.file_streaming: a file is read one piece at a time under both kinds of server."""

from __future__ import annotations

import asyncio
import io
import warnings
from collections.abc import AsyncGenerator, Generator
from typing import cast

from django.http import StreamingHttpResponse
from django.test import AsyncRequestFactory, RequestFactory, SimpleTestCase

from quickbbs.file_streaming import FILE_CHUNK_SIZE, file_chunks

DATA = bytes(number % 251 for number in range(FILE_CHUNK_SIZE * 3 + 100))


class CountingFile(io.BytesIO):
    """A file that counts how often it is read."""

    reads = 0

    def read(self, size: int | None = -1, /) -> bytes:
        """Count the read, then answer it."""
        self.reads += 1
        return super().read(size)


class TestFileChunks(SimpleTestCase):
    """`file_chunks()` for a WSGI request and for an ASGI request."""

    def setUp(self) -> None:
        """Open a file a little longer than three pieces."""
        self.file = CountingFile(DATA)

    def test_wsgi_reads_as_it_sends_and_closes_when_the_visitor_leaves(self) -> None:
        """One read has been made when the first piece is sent."""
        chunks = cast(Generator[bytes], file_chunks(RequestFactory().get("/"), lambda: self.file, len(DATA)))
        assert next(chunks) == DATA[:FILE_CHUNK_SIZE]
        assert self.file.reads == 1
        chunks.close()
        assert self.file.closed

    def test_asgi_reads_as_it_sends_and_closes_when_the_visitor_leaves(self) -> None:
        """One read has been made when the first piece is sent."""

        async def take_one_piece() -> None:
            chunks = cast(AsyncGenerator[bytes], file_chunks(AsyncRequestFactory().get("/"), lambda: self.file, len(DATA)))
            assert await anext(chunks) == DATA[:FILE_CHUNK_SIZE]
            assert self.file.reads == 1
            await chunks.aclose()

        asyncio.run(take_one_piece())
        assert self.file.closed

    def test_only_the_length_asked_for_is_sent(self) -> None:
        """A length ends mid-piece, and one past the end of the file stops at the end."""
        for length in (10, FILE_CHUNK_SIZE + 10, len(DATA) + 10):
            with self.subTest(length=length):
                chunks = file_chunks(RequestFactory().get("/"), lambda: io.BytesIO(DATA), length)
                assert b"".join(cast(Generator[bytes], chunks)) == DATA[:length]

    def test_django_streams_the_response_under_both_servers(self) -> None:
        """Django warns when it has to hold a whole response in memory."""

        async def collect(response: StreamingHttpResponse) -> bytes:
            return b"".join([chunk async for chunk in response])

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            wsgi = StreamingHttpResponse(file_chunks(RequestFactory().get("/"), lambda: io.BytesIO(DATA), len(DATA)))
            asgi = StreamingHttpResponse(file_chunks(AsyncRequestFactory().get("/"), lambda: io.BytesIO(DATA), len(DATA)))
            assert b"".join(wsgi) == DATA
            assert asyncio.run(collect(asgi)) == DATA
