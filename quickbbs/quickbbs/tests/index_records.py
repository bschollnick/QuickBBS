"""Helpers that create the database records tests need, without touching the filesystem."""

from __future__ import annotations

from typing import Any

from filetypes.models import filetypes
from quickbbs.models import DirectoryIndex, FileIndex


def get_filetype(fileext: str) -> filetypes:
    """Return the filetypes record for an extension, such as ".txt"."""
    return filetypes.objects.get(fileext=fileext)


def padded_sha(prefix: str) -> str:
    """Return prefix padded with zeros to the 64 characters of a SHA256 hash."""
    return prefix.ljust(64, "0")[:64]


def create_file_record(
    directory: DirectoryIndex,
    name: str,
    *,
    file_sha256: str | None,
    unique_sha256: str | None,
    filetype: filetypes,
    **fields: Any,
) -> FileIndex:
    """Create a minimal FileIndex record.

    Args:
        directory: The folder the file is in.
        name: The file's name.
        file_sha256: Hash of the file's content.
        unique_sha256: Hash of the content and path.
        filetype: The file's type; see `get_filetype()`.
        **fields: Any other FileIndex field, or a replacement for a default set here.

    Returns:
        The saved record.
    """
    defaults: dict[str, Any] = {"lastscan": 0.0, "lastmod": 0.0, "delete_pending": False, "is_generic_icon": False}
    return FileIndex.objects.create(
        home_directory=directory,
        name=name,
        file_sha256=file_sha256,
        unique_sha256=unique_sha256,
        filetype=filetype,
        **(defaults | fields),
    )
