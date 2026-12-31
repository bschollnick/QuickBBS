"""
Thumbnail serving views for QuickBBS Gallery.

Handles serving directory and file thumbnails with cover image selection,
thumbnail generation, and fallback to generic icons.
"""

import logging
import warnings

from django.core.handlers.wsgi import WSGIRequest
from django.db import transaction
from django.db.models.functions import Length
from django.http import Http404, HttpResponseBadRequest
from django.http.response import HttpResponseBase
from django.utils.cache import get_conditional_response
from PIL import Image

from frontend.serve_up import gallery_cache_control
from quickbbs.common import normalize_sha_input, require_login_if_configured
from quickbbs.directoryindex import drop_outdated_caches_for_sha
from quickbbs.fileindex import FILEINDEX_SR_FILETYPE_HOME_VIRTUAL
from quickbbs.models import DirectoryIndex, FileIndex
from thumbnails.exceptions import (
    OrphanedFileIndex,
    OrphanedThumbnail,
    ThumbnailGenerationError,
)
from thumbnails.models import (
    THUMBNAIL_CACHE_SECONDS,
    THUMBNAILFILES_PR_FILEINDEX_FILETYPE,
    ThumbnailFiles,
)

logger = logging.getLogger()

# Requests for a size that is not listed get the small thumbnail.
_STORED_SIZE_BY_REQUESTED_SIZE = {"small": "small", "medium": "large", "large": "large"}

warnings.simplefilter("ignore", Image.DecompressionBombWarning)


@require_login_if_configured
def thumbnail_dir(request: WSGIRequest, dir_sha256: str | None = None):
    """
    Serve directory thumbnail using prioritized cover image selection.

    Uses DirectoryIndex.get_cover_image() to select thumbnails based on priority filenames
    (e.g., "cover", "title") before falling back to the first available file.

    Args:
        request: Django Request object.
        dir_sha256: The dir_fqpn_sha256 of the directory.

    Returns:
        FileResponse containing the cover thumbnail JPEG, 304 Not Modified when
        the browser already has it, or the directory's generic icon when no
        cover image can be found or its thumbnail cannot be made.

    Raises:
        Http404: If the directory cannot be found.
    """
    # Use optimized model method with prefetched relationships
    if dir_sha256 is None:
        raise Http404("No directory sha256 supplied")
    dir_sha256 = normalize_sha_input(dir_sha256)

    # Another server process may have rescanned or invalidated this directory.
    drop_outdated_caches_for_sha(dir_sha256)
    success, directory = DirectoryIndex.search_for_directory_by_sha(dir_sha256)
    if not success or directory is None:
        logger.warning("Directory not found for thumbnail request: %s", dir_sha256)
        raise Http404(f"Directory not found: {dir_sha256}")

    # A current cover with a stored thumbnail needs nothing else.
    try:
        cover_image = directory.thumbnail
        if cover_image and directory.is_cached and not cover_image.is_generic_icon and cover_image.filetype.can_have_thumbnail:
            response = _send_stored_thumbnail(request, cover_image, "small")
            if response is not None:
                return response
    except FileIndex.DoesNotExist:
        logger.warning("The cover of %s no longer exists; choosing another", directory.fqpndirectory)
        directory.invalidate_thumb()

    # A changed directory may have a better cover
    if not directory.is_cached:
        directory.invalidate_thumb()

    cover_image = directory.get_cover_image()

    # If no cover image found, try syncing from disk and retry
    if not cover_image:
        from quickbbs.directoryindex import update_database_from_disk  # pylint: disable=import-outside-toplevel

        update_database_from_disk(directory)
        cover_image = directory.get_cover_image()

    # If still no cover image found, return default directory icon
    if not cover_image:
        return directory.filetype.send_thumbnail()

    if directory.thumbnail_id != cover_image.pk or not cover_image.cover_image:
        _assign_cover(directory, cover_image)

    response = _send_stored_thumbnail(request, cover_image, "small")
    if response is not None:
        return response

    # The cover has no thumbnail yet, so make it now
    try:
        thumbnail = ThumbnailFiles.get_or_create_thumbnail_record(
            str(cover_image.file_sha256),
            suppress_save=False,
            prefetch_related_thumbnail=THUMBNAILFILES_PR_FILEINDEX_FILETYPE,
            select_related_fileindex=("filetype",),
        )
    except (OrphanedThumbnail, OrphanedFileIndex) as exc:
        logger.warning(
            "Deleting thumbnail for directory cover %s: %s",
            directory.fqpndirectory,
            exc,
        )
        exc.thumbnail.delete()
        return directory.filetype.send_thumbnail()

    # A failed generation marks the file, so the next request chooses another cover.
    if not thumbnail.small_thumb:
        return directory.filetype.send_thumbnail()
    return thumbnail.send_thumbnail(size="small", index_data_item=cover_image)


def _assign_cover(directory: DirectoryIndex, cover_image: FileIndex) -> None:
    """Record `cover_image` as the directory's cover, and flag the file so get_cover_image() prefers it."""
    with transaction.atomic():
        directory.thumbnail = cover_image
        directory.is_generic_icon = False
        directory.save(update_fields=["thumbnail", "is_generic_icon"])
        if not cover_image.cover_image:
            cover_image.cover_image = True
            cover_image.save(update_fields=["cover_image"])


def _send_stored_thumbnail(request: WSGIRequest, file: FileIndex, size: str) -> HttpResponseBase | None:
    """
    Send a file's stored thumbnail, reading only the requested size.

    A browser that already has the thumbnail gets 304 Not Modified, for which
    the database supplies the size of the thumbnail and not its content.

    Args:
        request: Django Request object
        file: The file whose thumbnail to send. It must not be marked as a generic icon.
        size: Validated thumbnail size (small or large)

    Returns:
        The response, or None when that size has not been generated.
    """
    column = f"{size}_thumb"
    stored = ThumbnailFiles.objects.filter(sha256_hash=file.file_sha256)

    if "If-None-Match" in request.headers:
        blob_size = stored.values_list(Length(column), flat=True).first()
        etag = ThumbnailFiles.etag_for(file, blob_size) if blob_size else None
        not_modified = get_conditional_response(request, etag=etag) if etag else None
        if etag and not_modified is not None:
            not_modified["ETag"] = etag
            not_modified["Cache-Control"] = gallery_cache_control(THUMBNAIL_CACHE_SECONDS)
            return not_modified

    thumbnail = stored.only("id", "sha256_hash", column).first()
    if thumbnail is None or not getattr(thumbnail, column):
        return None
    return thumbnail.send_thumbnail(filename_override=file.name, size=size, index_data_item=file)


def _serve_existing_thumbnail(request: WSGIRequest, sha256: str, thumbsize: str):
    """
    Serve an already-generated thumbnail without the generation lock.

    Read-only fast path for thumbnail_file: resolves the FileIndex via the
    cached get_by_sha256 lookup, honors the generic-icon and link
    short-circuits, then sends the requested size with _send_stored_thumbnail.

    Args:
        request: Django Request object
        sha256: The sha256 of the file - FileIndex object
        thumbsize: Validated thumbnail size (small or large)

    Returns:
        An HTTP response when the request can be satisfied without generation,
        or None when the caller must fall through to the locked
        get_or_create_thumbnail_record path (record or requested size missing).
    """
    index_data_item = FileIndex.get_by_sha256(sha256, unique=False, select_related=FILEINDEX_SR_FILETYPE_HOME_VIRTUAL)
    if index_data_item is None:
        return None

    # Return generic icon if filetype is generic OR if file is marked as generic icon
    if index_data_item.filetype.generic or index_data_item.is_generic_icon:
        return index_data_item.filetype.send_thumbnail()

    # Handle link files: if this is a link type with a virtual_directory,
    # delegate to the virtual directory's thumbnail
    if index_data_item.filetype.is_link and index_data_item.virtual_directory:
        return thumbnail_dir(request, index_data_item.virtual_directory.dir_fqpn_sha256)

    try:
        return _send_stored_thumbnail(request, index_data_item, thumbsize)
    except (OSError, ValueError, AttributeError, ThumbnailGenerationError) as e:
        # If thumbnail serving fails, mark ALL files with this SHA256 as generic
        # Use FileIndex classmethod to ensure layout cache is cleared
        logger.warning("Thumbnail serving failed for %s: %s", index_data_item.name, e)
        FileIndex.set_generic_icon_for_sha(sha256, is_generic=True, clear_cache=True)
        return index_data_item.filetype.send_thumbnail()


@require_login_if_configured
def thumbnail_file(request: WSGIRequest, sha256: str):
    """
    Create and serve a thumbnail for a specific file.

    Steady state (thumbnail already generated) is served by the read-only
    fast path in _serve_existing_thumbnail: one cached FileIndex lookup plus
    one single-column SELECT of the requested blob size. Only when the record
    or the requested size is missing does the request call
    get_or_create_thumbnail_record, which takes the transaction + advisory
    lock needed to serialize generation, and then take the fast path again.

    Args:
        request: Django Request object. The optional ?size= query parameter
            selects small (default) or large; medium selects large.
        sha256: The file_sha256 of the FileIndex record.

    Returns:
        FileResponse containing the thumbnail JPEG; 304 Not Modified when the
        browser already has it; the filetype's generic
        icon for generic/failed files; or HttpResponseBadRequest when no
        FileIndex exists for the hash.
    """
    sha256 = normalize_sha_input(sha256)
    thumbsize = _STORED_SIZE_BY_REQUESTED_SIZE.get(request.GET.get("size", "small").lower(), "small")

    response = _serve_existing_thumbnail(request, sha256, thumbsize)
    if response is not None:
        return response

    # Slow path: no thumbnail record, or the requested size is not yet
    # generated — take the locked generation path.
    try:
        thumbnail = ThumbnailFiles.get_or_create_thumbnail_record(
            sha256, suppress_save=False, prefetch_related_thumbnail=THUMBNAILFILES_PR_FILEINDEX_FILETYPE, select_related_fileindex=("filetype",)
        )
    except (OrphanedThumbnail, OrphanedFileIndex) as exc:
        logger.warning(
            "Deleting thumbnail for file SHA256 %s: %s",
            sha256,
            exc,
        )
        exc.thumbnail.delete()
        return HttpResponseBadRequest(content="File no longer exists in gallery.")

    response = _serve_existing_thumbnail(request, sha256, thumbsize)
    if response is not None:
        return response

    # The file is no longer on disk, so show the icon until its record is removed
    file = thumbnail.FileIndex.first()
    if file is None:
        return HttpResponseBadRequest(content="No associated file data found.")
    return file.filetype.send_thumbnail()
