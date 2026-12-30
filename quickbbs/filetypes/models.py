"""
File type registry for QuickBBS: one row per file extension.

The table is tiny and read-heavy, so it is loaded once into a module-level
dict (get_ftype_dict / load_filetypes) and all lookups are served from
memory. Seed/refresh the table with `manage.py refresh_filetypes`.
"""

import io
import logging
from mimetypes import guess_type
from typing import TYPE_CHECKING

from django.db import models

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager

    from quickbbs.models import DirectoryIndex, FileIndex

logger = logging.getLogger(__name__)

# Single in-memory cache for the full filetypes table dict (loaded once at startup)
_filetypes_dict: dict[str, "filetypes"] | None = None


class filetypes(models.Model):
    """A registered file extension and its handling flags.

    Keyed by `fileext` (primary key — lowercase, includes the dot). The
    is_image/is_movie/is_pdf/... booleans drive dispatch decisions (e.g.
    which thumbnail backend handles the file), `generic` marks types served
    with a stock icon, and `thumbnail` holds that icon's image bytes.

    Example:
        >>> ft = filetypes.return_filetype(".mp4")
        >>> ft.is_movie, ft.is_image
        (True, False)
    """

    fileext = models.CharField(
        primary_key=True, db_index=True, max_length=10, unique=True
    )  # File Extension (eg. .html, includes the DOT). Always stored lowercase.
    generic = models.BooleanField(default=False)

    icon_filename = models.CharField(max_length=384, default="", blank=True)  # FQFN of the file itself
    color = models.CharField(max_length=7, default="000000")
    # Cell background in dark mode; color is the light mode one. Hex digits without the "#".
    dark_bg_color = models.CharField(max_length=7, default="2E2E2E")

    # ftypes dictionary in constants / ftypes
    filetype = models.IntegerField(default=0, blank=True, null=True)
    mimetype = models.CharField(max_length=128, default="application/octet-stream", null=True)
    # quick testers.
    # Originally going to be filetype only, but the SQL got too large
    # (eg retrieve all graphics, became is JPEG, GIF, TIF, BMP, etc)
    # so is_image is easier to fetch.
    # Note: Individual db_index removed - table is small and cached in memory at startup.
    # Query patterns are covered by composite Meta indexes (thumbnailable, dir_link, text).
    is_image = models.BooleanField(default=False)
    is_archive = models.BooleanField(default=False)
    is_pdf = models.BooleanField(default=False)
    is_movie = models.BooleanField(default=False)
    is_audio = models.BooleanField(default=False)
    is_dir = models.BooleanField(default=False)
    is_text = models.BooleanField(default=False)
    is_html = models.BooleanField(default=False)
    is_markdown = models.BooleanField(default=False)
    is_link = models.BooleanField(default=False)

    thumbnail = models.BinaryField(default=b"", null=True)

    # Reverse ForeignKey relationships
    dirs_filetype_data: "RelatedManager[DirectoryIndex]"  # From DirectoryIndex.filetype
    file_filetype_data: "RelatedManager[FileIndex]"  # From FileIndex.filetype

    def __str__(self) -> str:
        return f"{self.fileext}"

    def send_thumbnail(self):
        """
        Send the icon for this file type.

        A type with no stored icon (images and PDFs) is sent the ".none" icon.

        Returns:
            FileResponse containing the icon's image bytes, with the content
            type of the icon.
        """
        # Create a fresh BytesIO object each time - FileResponse will close it after sending
        # Cannot use cached_property because Django closes the file handle after response
        from frontend.serve_up import send_file_response

        icon_type = self if self.thumbnail else filetypes.return_filetype(".none")
        return send_file_response(
            filename=icon_type.icon_filename,
            content_to_send=io.BytesIO(icon_type.thumbnail or b""),
            mtype=guess_type(icon_type.icon_filename)[0] or "image/jpeg",
            attachment=False,
            expiration=300,
        )

    @property
    def can_have_thumbnail(self) -> bool:
        """
        Return True if thumbnails are made from files of this type.

        Images, movies and PDFs have one. Generic types are shown with their
        filetype icon, and links with the thumbnail of their target.
        """
        return not self.generic and not self.is_link and (self.is_image or self.is_movie or self.is_pdf)

    @staticmethod
    def thumbnail_extensions() -> list[str]:
        """
        Return the extensions of every type that can have a thumbnail.

        Reads the in-memory dict loaded by get_ftype_dict() — no DB query.

        Returns:
            Values for a `filetype__in` filter, e.g. [".jpg", ".mp4", ".pdf"].
        """
        return [fileext for fileext, filetype in get_ftype_dict().items() if filetype.can_have_thumbnail]

    @staticmethod
    def _normalize_extension(fileext: str) -> str:
        """
        Normalize a file extension to its consistent format.

        Args:
            fileext: File extension to normalize.

        Returns:
            Normalized extension (lowercase, stripped, with dot prefix).
            Empty and "unknown" values normalize to ".none".
        """
        fileext = fileext.lower().strip()
        if fileext in ("", "unknown"):
            fileext = ".none"
        if not fileext.startswith("."):
            fileext = "." + fileext
        return fileext

    @staticmethod
    def filetype_exists_by_ext(fileext: str) -> bool:
        """
        Check if a filetype exists by its file extension.

        Looks up from the in-memory dict loaded by get_ftype_dict() — no DB query.

        Args:
            fileext: The file extension to check; normalized to lowercase
                with a dot prefix (e.g. .html).

        Returns:
            True if the filetype exists, False otherwise (including for
            extensionless ".none").

        Example:
            >>> filetypes.filetype_exists_by_ext(".jpg")
            True
            >>> filetypes.filetype_exists_by_ext(".xyz")
            False
        """
        fileext = filetypes._normalize_extension(fileext)
        if fileext == ".none":
            return False
        return fileext in get_ftype_dict()

    @staticmethod
    def return_filetype(fileext: str) -> "filetypes":
        """
        Return filetype object for the given file extension.

        Looks up from the in-memory dict loaded by get_ftype_dict() — no DB query.

        Args:
            fileext: File extension (e.g. 'gif', 'jpg', '.mp4'). Will be
                normalized to lowercase with a dot prefix.

        Returns:
            The filetypes object for the specified extension.

        Raises:
            KeyError: If the extension is not registered in the filetypes table.

        Example:
            >>> filetypes.return_filetype("mp4").is_movie
            True
        """
        fileext = filetypes._normalize_extension(fileext)
        return get_ftype_dict()[fileext]

    class Meta:
        """Model metadata: composite indexes for thumbnailable, dir/link, and text queries."""

        verbose_name = "File Type"
        verbose_name_plural = "File Types"
        indexes = [
            # Composite index for thumbnailable file queries (images, movies, PDFs)
            models.Index(fields=["is_image", "is_movie", "is_pdf"], name="filetypes_thumbnailable_idx"),
            # Composite index for directory and link filtering
            models.Index(fields=["is_dir", "is_link"], name="filetypes_dir_link_idx"),
            # Composite index for text content queries
            models.Index(fields=["is_text", "is_html", "is_markdown"], name="filetypes_text_idx"),
        ]


def get_ftype_dict() -> dict[str, "filetypes"]:
    """
    Return filetypes information from database as a dictionary.

    Loads the full filetypes table once into a module-level dict and returns
    it on every subsequent call — no repeated DB queries. Call
    load_filetypes(force=True) to reload after the table changes.

    Returns:
        Dictionary of all filetype objects keyed by their primary key
        (fileext string, e.g. ".jpg").
    """
    global _filetypes_dict  # pylint: disable=global-statement
    # The local name keeps the result valid if another thread clears the global.
    loaded_filetypes = _filetypes_dict
    if loaded_filetypes is None:
        loaded_filetypes = _filetypes_dict = filetypes.objects.in_bulk()
    return loaded_filetypes


def load_filetypes(force: bool = False) -> dict[str, "filetypes"]:
    """
    Load file type data from the database into the module-level cache.

    Other threads keep reading the previous copy until the new one is ready.
    A failed reload clears the cache and propagates, so no caller continues
    with outdated filetype data.

    Args:
        force: If True, reload from the database even if already cached.

    Returns:
        Dictionary of filetype objects keyed by fileext string.

    Raises:
        SynchronousOnlyOperation: If called from an async context. Async
            callers must wrap with sync_to_async(), as FiletypeLoaderMiddleware
            does.
        DatabaseError: If the reload query fails.
    """
    global _filetypes_dict  # pylint: disable=global-statement
    loaded_filetypes = _filetypes_dict
    if loaded_filetypes and not force:
        return loaded_filetypes

    logger.info("Loading FileType data from database...")
    try:
        loaded_filetypes = filetypes.objects.in_bulk()
    except Exception:
        _filetypes_dict = None
        raise
    _filetypes_dict = loaded_filetypes
    return loaded_filetypes
