"""
Serve Resources, and Static documents from Django
"""

import logging
import ntpath
import os
import os.path
from typing import IO

from django.conf import settings
from django.http import FileResponse, Http404, StreamingHttpResponse
from django.utils.http import content_disposition_header, http_date

# TODO: Examine django-sage-streaming as a replacement for RangedFileResponse
# https://github.com/sageteamorg/django-sage-streaming
from ranged_fileresponse import RangedFileResponse

from quickbbs.file_streaming import file_chunks

logger = logging.getLogger()


def gallery_cache_control(max_age: int) -> str:
    """
    Return the Cache-Control value for gallery content: files, thumbnails and icons.

    With QUICKBBS_REQUIRE_LOGIN on, only the visitor's own browser may keep a
    copy. Otherwise a shared cache, such as a proxy, may keep one too.

    Args:
        max_age: Seconds a copy may be used before it is checked again.

    Returns:
        The header value, starting with "private" or "public".
    """
    scope = "private" if settings.QUICKBBS_REQUIRE_LOGIN else "public"
    return f"{scope}, max-age={max_age}"


def _parse_range_header(header: str, file_size: int) -> tuple[int, int] | None:
    """
    Parse an HTTP Range header and return (start, stop) as a half-open interval.

    Only handles single-range byte requests (the only form browsers send for video).
    Returns None for malformed or unsatisfiable headers.

    Args:
        header: Value of the HTTP Range header (e.g. "bytes=0-1023").
        file_size: Total size of the file in bytes.

    Returns:
        (start, stop) tuple where stop is exclusive, or None if invalid.
    """
    if not header or not header.startswith("bytes="):
        return None
    range_spec = header[6:]
    if "," in range_spec:
        return None  # multipart ranges not supported
    start_str, _, end_str = range_spec.partition("-")
    try:
        if not start_str:
            # suffix form: bytes=-N  (last N bytes)
            start = file_size - int(end_str)
            stop = file_size
        else:
            start = int(start_str)
            stop = int(end_str) + 1 if end_str else file_size
    except ValueError:
        return None
    if start < 0 or start >= file_size or start >= stop:
        return None
    stop = min(stop, file_size)
    return start, stop


def build_ranged_response(
    request,
    path: str,
    file_stat: os.stat_result,
    content_type: str,
    filename: str,
    expiration: int,
) -> StreamingHttpResponse:
    """
    Build a memory-efficient streaming response for a whole file or a byte range.

    file_chunks() reads the file in pieces under both ASGI and WSGI, so the
    full file is never loaded into memory.  Handles both initial full-file requests (no Range header) and byte-range requests
    (Range header present, responds 206 Partial Content).

    Last-Modified lets ConditionalGetMiddleware answer 304 when the browser's
    copy is current. A browser resuming a download sends that date back as
    If-Range, and gets the whole file if the date no longer matches.

    Args:
        request: Django request object.
        path: Absolute path to the video file on disk.
        file_stat: os.stat() result for the file, giving its size and modification time.
        content_type: MIME type string (e.g. "video/mp4").
        filename: Sanitized filename for Content-Disposition header.
        expiration: Cache-Control max-age in seconds.

    Returns:
        StreamingHttpResponse with appropriate status (200 or 206) and headers.
    """
    file_size = file_stat.st_size
    last_modified = http_date(file_stat.st_mtime)
    range_header = request.META.get("HTTP_RANGE", "")
    if request.META.get("HTTP_IF_RANGE", last_modified) != last_modified:
        range_header = ""
    parsed = _parse_range_header(range_header, file_size) if range_header else None

    if parsed is None:
        # No valid Range header — serve the full file as a streaming 200
        start, stop = 0, file_size
    else:
        start, stop = parsed

    def open_at_start() -> IO[bytes]:
        """Open the file at the first byte to send."""
        handle = open(path, "rb")  # pylint: disable=consider-using-with
        handle.seek(start)
        return handle

    response = StreamingHttpResponse(
        file_chunks(request, open_at_start, stop - start),
        status=200 if parsed is None else 206,
        content_type=content_type,
    )
    response["Accept-Ranges"] = "bytes"
    response["Content-Length"] = stop - start
    response["Last-Modified"] = last_modified
    response["Cache-Control"] = gallery_cache_control(expiration)
    if parsed is not None:
        response["Content-Range"] = f"bytes {start}-{stop - 1}/{file_size}"
    if disposition := content_disposition_header(as_attachment=False, filename=sanitize_filename_for_http(filename)):
        response["Content-Disposition"] = disposition
    return response


class SizedFileWrapper:
    """
    Wrap a file handle with a pre-computed `.size` attribute.

    RangedFileResponse (via RangedFileReader) checks for `.size` on the file
    object. If absent, it falls back to ``len(self.f.read())`` — which reads
    the *entire* file into memory just to measure it. For large videos this
    causes memory usage to balloon proportionally to file size.

    Passing the OS-reported file size avoids that read entirely.
    """

    __slots__ = ("_f", "size")

    def __init__(self, file_handle, size: int) -> None:
        """Wrap an open file handle and record its size.

        Args:
            file_handle: Open binary file object to delegate to.
            size: OS-reported file size in bytes.
        """
        self._f = file_handle
        self.size = size

    def read(self, *args):
        """Delegate read() to the wrapped file handle."""
        return self._f.read(*args)

    def seek(self, *args):
        """Delegate seek() to the wrapped file handle."""
        return self._f.seek(*args)

    def tell(self):
        """Delegate tell() to the wrapped file handle."""
        return self._f.tell()

    def close(self):
        """Delegate close() to the wrapped file handle."""
        return self._f.close()

    def __iter__(self):
        return iter(self._f)


def open_sized_file(path: str) -> SizedFileWrapper:
    """
    Open a file for reading and return a SizedFileWrapper.

    Args:
        path: Absolute path to the file.

    Returns:
        SizedFileWrapper with `.size` pre-populated from OS stat.
    """
    fh = open(path, "rb")  # pylint: disable=consider-using-with
    size = os.fstat(fh.fileno()).st_size
    return SizedFileWrapper(fh, size)


# Translation table for sanitizing filenames - faster than regex
# Removes: control chars (0x00-0x1F, 0x7F), angle brackets (<>)
# Replaces: semicolon with underscore (header parameter separator)
_SANITIZE_TABLE = str.maketrans(
    {
        ";": "_",
        "<": None,
        ">": None,
        "\x7f": None,
        **{chr(i): None for i in range(0x20)},
    }
)


def sanitize_filename_for_http(filename: str) -> str:
    """
    Sanitize filename for safe use in Content-Disposition headers.

    Removes control characters and characters that could cause header injection
    or filename confusion. This prevents:
    - HTTP header injection (via newlines, semicolons)
    - Filename truncation (via angle brackets)
    - Control character exploits

    Args:
        filename: Original filename from filesystem

    Returns:
        Sanitized filename safe for HTTP headers

    Example:
        >>> sanitize_filename_for_http("test.pdf")
        'test.pdf'
        >>> sanitize_filename_for_http("file;evil.exe")
        'file_evil.exe'
        >>> sanitize_filename_for_http("<script>alert(1)</script>.txt")
        'scriptalert(1)script.txt'
    """
    # Use translate() - faster than regex for character removal/replacement
    filename = filename.translate(_SANITIZE_TABLE).strip()
    return filename or "download.bin"


def _safe_join(base: str, pathstr: str) -> str | None:
    """
    Join a user-supplied relative path onto a trusted base directory safely.

    Resolves symlinks and ".." segments in the candidate path and confirms the
    result still lives under ``base``. Returns None if the path would escape the
    base directory, preventing path-traversal / arbitrary-file-read attacks,
    or contains a null character. A path that starts with "/", "\\" or a drive
    letter is refused before the disk is touched: on Windows, looking up
    "//server/share" contacts that server.

    ASYNC-SAFE: Pure function with filesystem checks only (realpath stats only).

    Args:
        base: Trusted base directory the result must stay within.
        pathstr: Untrusted relative path from the request URL.

    Returns:
        Absolute path within ``base`` if safe, None otherwise.
    """
    if pathstr.startswith(("/", "\\")) or ntpath.splitdrive(pathstr)[0]:
        return None
    base_real = os.path.realpath(base)
    try:
        candidate = os.path.realpath(os.path.join(base_real, pathstr))
    except ValueError:
        return None
    if candidate != base_real and not candidate.startswith(base_real + os.sep):
        return None
    return candidate


def _locate_static_or_resource_file(pathstr: str) -> str | None:
    """
    Locate file in resources or static directories.

    Checks RESOURCES_PATH first so that custom assets always win: resources/
    is the single source of truth for custom files, static/ holds only
    Django/third-party assets. If the same relative path exists in both
    directories, the static/ copy is stale (e.g. an old collectstatic
    artifact) and a warning is emitted, since it previously shadowed the
    resources/ copy.

    ASYNC-SAFE: Pure function with filesystem checks only

    Args:
        pathstr: Path to the static or resource file

    Returns:
        Absolute path to file if found, None otherwise
    """
    # SECURITY: pathstr is user-controlled and arrives via a <path:> URL converter
    # that permits ".." and "/". Django does not collapse ".." segments, so a
    # request sent with encoded/raw ".." (e.g. curl --path-as-is) would otherwise
    # let os.path.join escape the intended roots and read arbitrary files. Resolve
    # each candidate and confirm it stays under its base directory before serving.
    resource_file = _safe_join(settings.RESOURCES_PATH, pathstr)
    static_file = _safe_join(settings.STATIC_ROOT, pathstr)
    if resource_file and os.path.isfile(resource_file):
        if static_file and os.path.isfile(static_file):
            message = (
                f"Duplicate asset: '{pathstr}' exists in both resources/ and static/. "
                f"Serving {resource_file}; delete the stale copy {static_file}"
            )
            logger.warning(message)
            print(f"WARNING: {message}")
        return resource_file

    # Check static directory second
    if static_file and os.path.isfile(static_file):
        return static_file

    return None


def static_or_resources(request, pathstr: str | None = None):
    """
    Serve static or resource files from configured directories (WSGI sync mode).

    Resolves via `_locate_static_or_resource_file()`: RESOURCES_PATH
    first, then STATIC_ROOT. App-specific static folders are not searched.

    Args:
        request: Django request object
        pathstr: Path to the static or resource file

    Browsers keep a copy but check it before each use ("no-cache"), so a
    changed file shows at once. ConditionalGetMiddleware answers the check
    with a 304 while the ETag, made from the file's size and modification
    time, still matches.

    Returns:
        FileResponse containing the requested file

    Raises:
        Http404: If the file is not found in static or resources directories
    """
    if pathstr is None:
        raise Http404("No path specified")

    # Locate the file using shared logic
    file_path = _locate_static_or_resource_file(pathstr)
    if file_path:
        response = FileResponse(open(file_path, "rb"))  # pylint: disable=consider-using-with
        file_status = os.stat(file_path)
        response["Cache-Control"] = "public, no-cache"
        response["ETag"] = f'"{file_status.st_size:x}-{file_status.st_mtime_ns:x}"'
        response["Last-Modified"] = http_date(file_status.st_mtime)
        return response

    raise Http404(f"File {pathstr} not found in resources or static files")


def _build_file_response(content_to_send, filename: str, mtype: str, attachment: bool, expiration: int, request=None):
    """
    Build FileResponse or RangedFileResponse with shared logic.

    ASYNC-SAFE: Pure function with no I/O operations

    Args:
        content_to_send: File handle or bytes-like object to send
        filename: Name of the file to send
        mtype: MIME type of the file
        attachment: Whether to send as attachment (download) or inline
        expiration: Cache expiration time in seconds
        request: Optional Django request object for range requests

    Returns:
        FileResponse or RangedFileResponse with appropriate headers
    """
    # SECURITY: Sanitize filename to prevent header injection
    safe_filename = sanitize_filename_for_http(filename)

    if not request:
        response = FileResponse(
            content_to_send,
            content_type=mtype,
            as_attachment=attachment,
            filename=safe_filename,
        )
    else:
        response = RangedFileResponse(
            request,
            file=content_to_send,
            content_type=mtype,
            as_attachment=attachment,
            filename=safe_filename,
        )
    response["Cache-Control"] = gallery_cache_control(expiration)

    # Skip ETag generation to avoid ConditionalGetMiddleware overhead
    # ETags for large files require reading content, which is expensive
    if "ETag" in response:
        del response["ETag"]

    return response


def send_file_response(filename: str, content_to_send, mtype: str, attachment: bool, expiration: int = 300, request=None):
    """
    Send a file response with appropriate headers and caching (sync version).

    Args:
        filename: Name of the file to send
        content_to_send: File handle or bytes-like object to send
        mtype: MIME type of the file
        attachment: Whether to send as attachment (download) or inline
        expiration: Cache expiration time in seconds (default: 300)
        request: Optional Django request object for range requests

    Returns:
        FileResponse or RangedFileResponse with the file content

    Note:
        The file handle passed in content_to_send will be closed automatically
        by the response object. Do not use context managers for file handles.
    """
    # Use shared response builder
    return _build_file_response(content_to_send, filename, mtype, attachment, expiration, request)
