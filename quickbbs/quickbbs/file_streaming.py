"""Sending a file in pieces, under an ASGI server or a WSGI server.

Django holds a whole streaming response in memory when its iterator does not
match the server: an ordinary iterator under ASGI (Hypercorn), or an
asynchronous one under WSGI (`manage.py runserver`). `file_chunks()` returns
the kind that matches the request, and `ranged_file_response()` wraps it in the
response for a whole file or the part of it that was asked for.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable, Iterator
from typing import IO

from django.core.handlers.asgi import ASGIRequest
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse

#: Bytes read and sent at a time: 256 KB. Under ASGI, each read is one trip to a worker thread.
FILE_CHUNK_SIZE = 256 * 1024


#: One byte range: "bytes=first-last", "bytes=first-" or "bytes=-count".
#: int() raises ValueError for a number with thousands of digits, so 19 is the most accepted.
SINGLE_RANGE_PATTERN = re.compile(r"bytes=(\d{0,19})-(\d{0,19})", re.ASCII)


def parse_range_header(header: str, size: int) -> tuple[int, int] | None:
    """Return the part of a file that a Range header asks for.

    Args:
        header: The header's value, such as "bytes=0-1023".
        size: The file's size in bytes.

    Returns:
        The first byte, and the byte after the last. A first byte equal to or
        greater than `size` means the file has nothing in that range. None
        when the whole file is to be sent: for no header, an invalid one, one
        that asks for several ranges, or an empty file.
    """
    match = SINGLE_RANGE_PATTERN.fullmatch(header)
    if match is None or size == 0:
        return None
    first, last = match.groups()
    if not first:
        return (max(size - int(last), 0), size) if last else None
    start = int(first)
    if last and int(last) < start:
        return None
    return start, min(int(last) + 1, size) if last else size


def ranged_file_response(
    request: HttpRequest, open_at: Callable[[int], IO[bytes]], size: int, *, content_type: str, range_header: str
) -> HttpResponse | StreamingHttpResponse:
    """Return the response for a whole file, or for the part a Range header asks for.

    Args:
        request: The request being answered.
        open_at: Returns the open file, positioned at the byte number it is
            given. Called when sending starts, and never for a 416.
        size: The file's size in bytes.
        content_type: The Content-Type to send.
        range_header: The Range header's value, or "" to send the whole file.

    Returns:
        A 200 with the whole file, a 206 with one range, or an empty 416 when
        the range starts after the end of the file.
    """
    requested = parse_range_header(range_header, size)
    start, stop = requested or (0, size)
    if requested is not None and start >= size:
        return HttpResponse(status=416, content_type=content_type, headers={"Content-Range": f"bytes */{size}"})
    response = StreamingHttpResponse(file_chunks(request, lambda: open_at(start), stop - start), content_type=content_type)
    response["Content-Length"] = str(stop - start)
    if requested is not None:
        response.status_code = 206
        response["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    return response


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
