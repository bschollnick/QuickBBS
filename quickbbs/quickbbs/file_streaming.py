"""Sending a file in pieces, under an ASGI server or a WSGI server.

Django holds a whole streaming response in memory when its iterator does not
match the server: an ordinary iterator under ASGI (Hypercorn), or an
asynchronous one under WSGI (`manage.py runserver`). `file_chunks()` returns
the kind that matches the request.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from typing import IO

from django.core.handlers.asgi import ASGIRequest
from django.http import HttpRequest

#: Bytes read and sent at a time: 256 KB. Under ASGI, each read is one trip to a worker thread.
FILE_CHUNK_SIZE = 256 * 1024


def file_chunks(request: HttpRequest, open_file: Callable[[], IO[bytes]], length: int) -> Iterator[bytes] | AsyncIterator[bytes]:
    """Return an iterator over part of a file, for a `StreamingHttpResponse`.

    Args:
        request: The request being answered; its type tells which kind of
            server is running.
        open_file: Returns the open file, positioned at the first byte to
            send. Called when sending starts.
        length: How many bytes to send. A file that ends sooner ends the
            iterator.

    Returns:
        An asynchronous iterator for an ASGI request, otherwise an ordinary
        one. Each reads one piece at a time and closes the file at the end,
        or when the visitor leaves. For a HEAD request, which asks only for the
        headers, it opens and closes the file and sends nothing.
    """
    if request.method == "HEAD":
        length = 0
    if isinstance(request, ASGIRequest):
        return _asynchronous_chunks(open_file, length)
    return _synchronous_chunks(open_file, length)


def _synchronous_chunks(open_file: Callable[[], IO[bytes]], remaining: int) -> Iterator[bytes]:
    """Yield `remaining` bytes from the file, then close it."""
    with open_file() as handle:
        while remaining > 0 and (chunk := handle.read(min(FILE_CHUNK_SIZE, remaining))):
            remaining -= len(chunk)
            yield chunk


async def _asynchronous_chunks(open_file: Callable[[], IO[bytes]], remaining: int) -> AsyncIterator[bytes]:
    """Yield `remaining` bytes from the file, reading in a worker thread, then close it."""
    with await asyncio.to_thread(open_file) as handle:
        while remaining > 0 and (chunk := await asyncio.to_thread(handle.read, min(FILE_CHUNK_SIZE, remaining))):
            remaining -= len(chunk)
            yield chunk
