"""Serving a bundled game's own media, read from the `.zip` in place.

The game ships its own tag rules (`image_resolver.py`, which `if_player`
already uses); this module gives them a Django-shaped home rather than
reimplementing them. A tag becomes a URL here and bytes in
`story_views.story_image()`.

Opening a bundle parses its central directory: measured at 31.6 ms for
a 13,000-entry game bundle against 0.00023 ms for a lookup once open.
So an open source is cached for the worker's life and only closed when
evicted, or when the bundle's file changes: a bundle rebuilt in place is
reopened at its next lookup.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import zlib
from pathlib import Path
from typing import IO, Any

from django.conf import settings
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.utils.cache import get_conditional_response
from ink_engine.discovery import mount_game
from ink_engine.game_source import GameSource, GameSourceError, open_game_source
from ink_engine.media_resolver import FilesystemMediaResolver, cover_image_path, prose_styles_path

from quickbbs.file_streaming import file_chunks
from quickbbs.MonitoredCache import ThreadSafeLRUCache
from thumbnails.engine.engine import create_thumbnails_from_bytes
from thumbnails.engine.exceptions import MediaProcessingError
from thumbnails.models import ThumbnailFiles

logger = logging.getLogger(__name__)

#: How many bundles stay open at once. Each costs one file descriptor and
#: its table of contents; a library is a handful of games, not thousands.
MAX_OPEN_BUNDLES = 8


class _OpenBundleCache(ThreadSafeLRUCache):
    """An LRU of open bundles that closes what it evicts.

    A plain LRU would drop the reference and leak the descriptor.
    """

    def popitem(self) -> tuple[Any, Any]:
        key, source = super().popitem()
        try:
            source.close()
        except OSError as error:
            logger.warning("interactive_fiction.bundle_media: closing evicted bundle '%s': %s", key, error)
        return key, source


_open_bundles = _OpenBundleCache(maxsize=MAX_OPEN_BUNDLES)


#: Bundle path -> the (size, modification time in ns) of the file its open source read.
_bundle_stamps: dict[str, tuple[int, int]] = {}


def _file_stamp(bundle_path: Path) -> tuple[int, int] | None:
    """Return the bundle file's (size, modification time in ns), or None when it cannot be read."""
    try:
        status = os.stat(bundle_path)
    except OSError:
        return None
    return status.st_size, status.st_mtime_ns


def bundle_source(bundle_path: Path) -> GameSource | None:
    """Return an open source for one bundle, opening it if needed.

    An open source whose file has changed size or modification time since
    it was opened is closed, and the bundle is opened again.

    Args:
        bundle_path: The bundle's real filesystem path.

    Returns:
        The open source, or None when the bundle cannot be opened -- a
        missing or corrupt file is a real condition on a live server, not
        an exception for every caller to handle.
    """
    key = str(bundle_path)
    stamp = _file_stamp(bundle_path)
    source = _open_bundles.get(key)
    if source is not None:
        if stamp == _bundle_stamps.get(key):
            return source
        logger.info("interactive_fiction.bundle_media: '%s' changed on disk; reopening it", bundle_path.name)
        _open_bundles.pop(key, None)
        source.close()
    try:
        source = open_game_source(bundle_path)
    except GameSourceError as error:
        logger.warning("interactive_fiction.bundle_media: cannot open bundle '%s': %s", bundle_path.name, error)
        return None
    _open_bundles[key] = source
    if stamp is not None:
        _bundle_stamps[key] = stamp
    return source


def close_all_bundles() -> None:
    """Close every open bundle. For tests and shutdown."""
    while _open_bundles:
        _open_bundles.popitem()
    _bundle_stamps.clear()
    _game_image_resolvers.clear()


#: One game's resolver module, kept with its mount. Mounting per tag
#: costs ~50 ms against ~0.1 ms once held, and a turn resolves several.
_game_image_resolvers: dict[str, Any] = {}


def _game_resolver(bundle_path: Path):
    """Return the game's own resolver module, mounting the bundle once.

    Imports and so runs the game's Python: call it only for a story whose
    `Story.is_engine_trusted` is set.

    The mount is never released: the module stays imported
    for the worker's life, so dropping the `sys.path` entry would strand
    it. A second game with the same package name is the known cost, and
    `game_identity()` is what keeps published bundles distinct. The module
    reads the bundle through the source it is given (`bundle_source()`), so
    a bundle rebuilt in place is read anew.

    NOTE: A rebuilt bundle whose `image_resolver.py` changed runs the old module until the worker restarts.

    Args:
        bundle_path: The bundle holding the game.

    Returns:
        The imported `image_resolver` module, or None when the game
        ships none.
    """
    key = str(bundle_path)
    if key in _game_image_resolvers:
        return _game_image_resolvers[key]
    try:
        mounted = mount_game(bundle_path)
        game_image_resolver = __import__(f"{mounted.package}.image_resolver", fromlist=["image_resolver"])
    except (ImportError, AttributeError, ValueError) as error:
        logger.info("interactive_fiction.bundle_media: '%s' ships no image_resolver (%s); tags read literally", bundle_path.name, error)
        game_image_resolver = None
    _game_image_resolvers[key] = game_image_resolver
    return game_image_resolver


#: QuickBBS's own namespace for a character-creation option's image
#: (`character_creation.jinja`). These are the game's UI
#: assets, not story content, so the game's own story-tag resolver knows
#: nothing about them.
NEW_GAME_TAG_PREFIX = "newgame:"


def _resolve_new_game_image(source: GameSource, filename: str) -> str | None:
    """Find one character-creation image inside a bundle.

    A manifest names a bare filename. A game folder keeps these at its
    root, but the bundler places them under `UI/`, so both layouts are
    searched rather than assuming either.

    Args:
        source: The open bundle.
        filename: The manifest's own `image` value, e.g. "male.png".

    Returns:
        The path within the bundle, or None.
    """
    if source.exists(filename):
        return filename
    return next((name for name in source.iter_names() if name.rsplit("/", 1)[-1] == filename), None)


def resolve_tag_in_bundle(story_path: Path, tag: str, *, is_engine_trusted: bool) -> str | None:
    """Resolve one media tag to a path inside the bundle.

    `ink_engine.media_resolver.FilesystemMediaResolver` decides: the
    game's own `image_resolver.resolve_tag()` first, then the tag as a
    path, then the tag with each fallback extension. An untrusted game's
    `image_resolver` is never imported, so its tags are looked up as
    paths only.

    Args:
        story_path: The bundle holding the game.
        tag: The tag as the story wrote it.
        is_engine_trusted: The story's `Story.is_engine_trusted`, which
            permits running the game's own Python.

    Returns:
        The path within the bundle, or None when nothing answers it.
    """
    source = bundle_source(story_path)
    if source is None:
        return None
    if tag.startswith(NEW_GAME_TAG_PREFIX):
        return _resolve_new_game_image(source, tag[len(NEW_GAME_TAG_PREFIX) :])
    game_image_resolver = _game_resolver(story_path) if is_engine_trusted else None
    media_resolver = FilesystemMediaResolver(source, game_image_resolver, logger=logger, member_url=lambda path: path)
    found = media_resolver.resolve_each([("image", tag)])[0]
    return None if found is None else found.reference


#: Extension -> content type for what a game ships. `mimetypes` alone
#: answers None for several of these depending on the application's own registry.
_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".css": "text/css",
}


def content_type_for(path: str) -> str:
    """Return the content type to serve `path` as."""
    return _CONTENT_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")


def is_picture_or_video(path: str) -> bool:
    """Return whether `path` is a file type the story image and video addresses may serve."""
    return content_type_for(path).startswith(("image/", "video/"))


def _member_etag(bundle_path: Path, member: str) -> str | None:
    """Return an ETag that changes when the bundle's file does, or None when it cannot be read."""
    stamp = _file_stamp(bundle_path)
    if stamp is None:
        return None
    size, modified = stamp
    return f'"{size:x}-{modified:x}-{zlib.crc32(member.encode("utf-8")):x}"'


def open_member(bundle_path: Path, member: str) -> tuple[IO[bytes], int] | None:
    """Open one file inside a bundle for reading.

    Media is STORED rather than deflated (13,047 of one measured game
    bundle's 13,066 entries), so a seek is a seek and a Range request costs no
    decompression.

    Args:
        bundle_path: The bundle to read from.
        member: The path within it, as `resolve_tag_in_bundle()` answers.

    Returns:
        `(handle, total_size)`, or None when the bundle or member is
        missing. The caller owns the handle.
    """
    source = bundle_source(bundle_path)
    if source is None:
        return None
    try:
        handle, size = source.open_stream(member)
    except GameSourceError as error:
        logger.warning("interactive_fiction.bundle_media: reading '%s' from '%s': %s", member, bundle_path.name, error)
        return None
    return handle, size


def cover_member(bundle_path: Path) -> str | None:
    """Return the bundle's own cover image path, or None.

    The engine's `find_cover_image()` answers a displayable REFERENCE --
    a `data:` URI inlining the bytes, which is right for a desktop window
    with no server and wrong here. This answers the path instead, so the
    cover can be thumbnailed once and served by URL.

    Args:
        bundle_path: The bundle to look in.

    Returns:
        The path within the bundle, or None when the game ships no cover
        -- a cosmetic gap, not an error.
    """
    source = bundle_source(bundle_path)
    return cover_image_path(source) if source is not None else None


def prose_styles_member(bundle_path: Path) -> str | None:
    """Return the path of the game's own stylesheet in the bundle (its manifest's `PROSE_STYLES`, else `styles.css`), or None."""
    source = bundle_source(bundle_path)
    return prose_styles_path(source) if source is not None else None


def serve_member(request: HttpRequest, bundle_path: Path, member: str, *, cache_control: str, ranged: bool = False) -> HttpResponseBase:
    """Serve one file from inside a bundle as an HTTP response.

    Args:
        request: The incoming request, read for its conditional and Range headers.
        bundle_path: The bundle to read from.
        member: The path within it.
        cache_control: The `Cache-Control` value to send.
        ranged: Whether to honour a Range request. Videos need it for a
            browser to seek; images are sent whole.

    Returns:
        A 200, streamed for a picture or video, a 304 when the browser's copy is current, a 206
        for a satisfied Range request, or 404 when the member is missing.
    """
    opened = open_member(bundle_path, member)
    if opened is None:
        return HttpResponse(status=404)
    handle, size = opened
    etag = _member_etag(bundle_path, member)

    conditional = get_conditional_response(request, etag=etag)
    if conditional is not None:
        handle.close()
        conditional["Cache-Control"] = cache_control
        return conditional

    if is_picture_or_video(member):
        response = _member_response(
            request, handle, size, content_type=content_type_for(member), range_header=_range_header(request, etag) if ranged else ""
        )
    else:
        # A stylesheet: small, and AsyncSafeCompressionMiddleware compresses no asynchronous stream.
        with handle:
            response = HttpResponse(handle.read(), content_type=content_type_for(member))
    if ranged:
        response["Accept-Ranges"] = "bytes"
    if etag is not None:
        response["ETag"] = etag
    response["Cache-Control"] = cache_control
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _range_header(request: HttpRequest, etag: str | None) -> str:
    """Return the request's Range header, or "" when its If-Range names another version of the file."""
    if_range = request.headers.get("If-Range")
    return "" if if_range is not None and if_range != etag else request.headers.get("Range", "")


def _member_response(request: HttpRequest, handle: IO[bytes], size: int, *, content_type: str, range_header: str) -> HttpResponseBase:
    """Return the 200, 206 or 416 response for one open file, which it closes or streams."""
    match = re.match(r"bytes=(\d+)-(\d*)", range_header)
    if not match:
        whole = StreamingHttpResponse(file_chunks(request, lambda: handle, size), content_type=content_type)
        whole["Content-Length"] = str(size)
        return whole
    start = int(match.group(1))
    end = min(int(match.group(2)) if match.group(2) else size - 1, size - 1)
    if start > end:
        handle.close()
        refused = HttpResponse(status=416)
        refused["Content-Range"] = f"bytes */{size}"
        return refused
    handle.seek(start)
    length = end - start + 1
    partial = StreamingHttpResponse(file_chunks(request, lambda: handle, length), status=206, content_type=content_type)
    partial["Content-Range"] = f"bytes {start}-{end}/{size}"
    partial["Content-Length"] = str(length)
    return partial


def build_cover_thumbnail(bundle_path: Path):
    """Thumbnail a bundle's cover once, and return its `ThumbnailFiles` row.

    `ThumbnailFiles` is content-addressed on `sha256_hash`, so a cover
    owns a row keyed by its own bytes without any `FileIndex` -- which a
    bundle has none of. Its usual generation path resolves a FileIndex to
    read from, so the blobs are built here from the bundle's bytes
    directly and stored on the row.

    Args:
        bundle_path: The bundle whose cover to thumbnail.

    Returns:
        The populated `ThumbnailFiles` row, or None when the game ships
        no cover or its bytes cannot be rendered.
    """
    member = cover_member(bundle_path)
    if member is None:
        return None
    source = bundle_source(bundle_path)
    if source is None:
        return None
    try:
        raw = source.read_bytes(member)
    except GameSourceError as error:
        logger.warning("interactive_fiction.bundle_media: reading cover '%s': %s", member, error)
        return None

    digest = hashlib.sha256(raw).hexdigest()
    row = ThumbnailFiles.objects.filter(sha256_hash=digest).first()
    if row is not None and row.small_thumb:
        return row

    try:
        blobs = create_thumbnails_from_bytes(raw, settings.IMAGE_SIZE, output="JPEG", quality=settings.PIL_IMAGE_QUALITY)
    except (OSError, ValueError, MediaProcessingError) as error:
        logger.warning("interactive_fiction.bundle_media: cannot thumbnail cover '%s': %s", member, error)
        return None

    row, _created = ThumbnailFiles.objects.update_or_create(
        sha256_hash=digest,
        defaults={f"{size}_thumb": blobs.images.get(size) or None for size in ("small", "medium", "large")},
    )
    return row
