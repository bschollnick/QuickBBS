"""
Serve Resources, and Static documents from Django
"""

import functools
import logging
import ntpath
import os
import os.path
from typing import IO

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.utils.http import content_disposition_header, http_date

from quickbbs.file_streaming import ranged_file_response

logger = logging.getLogger(__name__)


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


def build_ranged_response(
    request,
    path: str,
    file_stat: os.stat_result,
    content_type: str,
    filename: str,
    expiration: int,
) -> HttpResponse | StreamingHttpResponse:
    """
    Build the response for a gallery file, or for the part a Range header asks for.

    Last-Modified lets ConditionalGetMiddleware answer 304 when the browser's
    copy is current. A browser resuming a download sends that date back as
    If-Range, and gets the whole file if the date no longer matches.

    Args:
        request: Django request object.
        path: Absolute path to the file on disk.
        file_stat: os.stat() result for the file, giving its size and modification time.
        content_type: MIME type string (e.g. "video/mp4").
        filename: The file's name, sanitized here for the Content-Disposition header.
        expiration: Cache-Control max-age in seconds.

    Returns:
        A 200 or 206 that streams the file, or a 416 when the range starts
        after the end of the file.
    """
    last_modified = http_date(file_stat.st_mtime)
    range_header = request.META.get("HTTP_RANGE", "")
    if request.META.get("HTTP_IF_RANGE", last_modified) != last_modified:
        range_header = ""

    def open_at(start: int) -> IO[bytes]:
        """Open the file at the first byte to send."""
        handle = open(path, "rb")  # pylint: disable=consider-using-with
        handle.seek(start)
        return handle

    response = ranged_file_response(request, open_at, file_stat.st_size, content_type=content_type, range_header=range_header)
    response["Accept-Ranges"] = "bytes"
    if response.status_code == 416:
        return response
    response["Last-Modified"] = last_modified
    response["Cache-Control"] = gallery_cache_control(expiration)
    if disposition := content_disposition_header(as_attachment=False, filename=sanitize_filename_for_http(filename)):
        response["Content-Disposition"] = disposition
    return response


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


@functools.cache
def _log_duplicate_asset(resource_file: str, static_file: str) -> None:
    """Log once per process that static/ holds a copy of a file in resources/."""
    logger.warning("Duplicate asset: serving %s; delete the stale copy %s", resource_file, static_file)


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
            _log_duplicate_asset(resource_file, static_file)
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


def send_file_response(filename: str, content_to_send, mtype: str, attachment: bool, expiration: int = 300) -> FileResponse:
    """
    Send a whole file with its content type, filename and cache lifetime.

    Args:
        filename: Name of the file to send
        content_to_send: Binary file object to send; the response closes it
        mtype: MIME type of the file
        attachment: Whether to send as attachment (download) or inline
        expiration: Cache expiration time in seconds (default: 300)

    Returns:
        FileResponse with the file content
    """
    response = FileResponse(
        content_to_send,
        content_type=mtype,
        as_attachment=attachment,
        filename=sanitize_filename_for_http(filename),
    )
    response["Cache-Control"] = gallery_cache_control(expiration)
    return response
