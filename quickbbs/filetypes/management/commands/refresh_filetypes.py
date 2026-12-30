"""Management command that seeds the filetypes table."""

from __future__ import annotations

import pathlib
import re
import sys
from mimetypes import guess_type
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, OperationalError, transaction

from filetypes.models import filetypes, load_filetypes

# Every is_* column, cleared. An entry sets the flags it has, so an extension moved
# to another list loses the flags of its former one.
CLEARED_TYPE_FLAGS: dict[str, bool] = {field.name: False for field in filetypes._meta.concrete_fields if field.name.startswith("is_")}


def _stored_icon(filename: str) -> dict[str, Any]:
    """Return the icon_filename and thumbnail values for an icon in ICONS_PATH."""
    return {"icon_filename": filename, "thumbnail": pathlib.Path(settings.ICONS_PATH, filename).read_bytes()}


def _configured_colors(setting_name: str, key: str) -> dict[str, str]:
    """Return the color and dark_bg_color values for a category or extension; CommandError if they are missing or malformed."""
    colors = getattr(settings, setting_name).get(key)
    if (
        not isinstance(colors, (tuple, list))
        or len(colors) != 2
        or not all(isinstance(color, str) and re.fullmatch(r"[0-9A-Fa-f]{6}", color) for color in colors)
    ):
        raise CommandError(
            f"{setting_name}[{key!r}] in quickbbs_settings.py must be two colors, light mode then dark mode, "
            f'each six hex digits without "#", such as ("DAEFF5", "003D4B"). Found: {colors!r}'
        )
    return {"color": colors[0], "dark_bg_color": colors[1]}


def _configured_color_overrides(registered_extensions: set[str]) -> dict[str, dict[str, str]]:
    """Return the color values for each extension in FILETYPE_COLOR_OVERRIDES; CommandError if one is not registered."""
    unknown_extensions = settings.FILETYPE_COLOR_OVERRIDES.keys() - registered_extensions
    if unknown_extensions:
        raise CommandError(
            "FILETYPE_COLOR_OVERRIDES in quickbbs_settings.py names extensions that are not registered: "
            f"{', '.join(sorted(unknown_extensions))}. Write each one in lowercase with its dot, as in the *_FILE_TYPES lists."
        )
    return {fileext: _configured_colors("FILETYPE_COLOR_OVERRIDES", fileext) for fileext in settings.FILETYPE_COLOR_OVERRIDES}


class Command(BaseCommand):
    """Seed or refresh the filetypes table from the extension lists in settings."""

    help = "Add, refresh, and revise the FileType table from settings extension lists"

    def refresh_filetypes(self) -> None:
        """Upsert one filetypes row per extension defined in settings.

        Builds entries from the settings lists (MOVIE_FILE_TYPES,
        GRAPHIC_FILE_TYPES, AUDIO/ARCHIVE/HTML/TEXT/MARKDOWN/LINK/PDF/BOOK
        lists, plus special .link/.inkj/.ink/.dir/.none entries). Colors come
        from FILETYPE_COLORS, or FILETYPE_COLOR_OVERRIDES for an extension
        listed there. When an
        extension has two entries, the later one wins. An is_* flag that an
        entry does not name is set to False; any other field it does not name
        is left untouched on an existing row.

        All rows are written in one transaction, then this process's
        in-memory copy is reloaded once.

        Raises:
            CommandError: If a color setting is missing or malformed, or an
                override names an unknown extension. No row is changed.
            DatabaseError: If the table cannot be read or written. No row is changed.
        """
        # Build list of filetype entries
        filetype_entries: list[dict[str, Any]] = []

        # Movie file types
        for ext in settings.MOVIE_FILE_TYPES:
            mimetype = guess_type(f"test.{ext}")[0]
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": False,
                        **_stored_icon("MovieIcon100.JPG"),
                        **_configured_colors("FILETYPE_COLORS", "movie"),
                        "filetype": settings.FTYPES["movie"],
                        "is_movie": True,
                        "mimetype": mimetype,
                    },
                }
            )

        # Audio file types
        for ext in settings.AUDIO_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": True,
                        **_stored_icon("MovieIcon100.JPG"),
                        **_configured_colors("FILETYPE_COLORS", "audio"),
                        "filetype": settings.FTYPES["audio"],
                        "is_audio": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # Archive file types
        for ext in settings.ARCHIVE_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": True,
                        **_stored_icon("1431973824_compressed.png"),
                        **_configured_colors("FILETYPE_COLORS", "archive"),
                        "filetype": settings.FTYPES["archive"],
                        "is_archive": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # HTML file types
        for ext in settings.HTML_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": True,
                        **_stored_icon("1431973779_html.png"),
                        **_configured_colors("FILETYPE_COLORS", "html"),
                        "filetype": settings.FTYPES["html"],
                        "is_html": True,
                        "is_text": False,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # Graphic file types
        for ext in settings.GRAPHIC_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": False,
                        **_configured_colors("FILETYPE_COLORS", "image"),
                        "filetype": settings.FTYPES["image"],
                        "is_image": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # Text file types
        for ext in settings.TEXT_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": True,
                        **_stored_icon("1431973815_text.png"),
                        **_configured_colors("FILETYPE_COLORS", "text"),
                        "filetype": settings.FTYPES["image"],
                        "is_text": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # Markdown file types
        for ext in settings.MARKDOWN_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": True,
                        **_stored_icon("1431973815_text.png"),
                        **_configured_colors("FILETYPE_COLORS", "markdown"),
                        "filetype": settings.FTYPES["image"],
                        "is_markdown": True,
                        "is_text": False,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # Link file types
        for ext in settings.LINK_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": False,
                        **_stored_icon("redirecting-link.png"),
                        **_configured_colors("FILETYPE_COLORS", "link"),
                        "filetype": settings.FTYPES["link"],
                        "is_link": True,
                        "is_image": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                    },
                }
            )

        # PDF file types
        for ext in settings.PDF_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": False,
                        **_configured_colors("FILETYPE_COLORS", "pdf"),
                        "filetype": settings.FTYPES["image"],
                        "is_pdf": True,
                        "mimetype": guess_type(f"test{ext}")[0],
                    },
                }
            )

        # Book file types
        for ext in settings.BOOK_FILE_TYPES:
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": True,
                        **_stored_icon("epub-logo.gif"),
                        **_configured_colors("FILETYPE_COLORS", "epub"),
                        "filetype": settings.FTYPES["epub"],
                        "mimetype": guess_type(f"test{ext}")[0],
                    },
                }
            )

        # Special single entries
        filetype_entries.extend(
            [
                {
                    "fileext": ".link",
                    "defaults": {
                        "generic": True,
                        **_stored_icon("redirecting-link.png"),
                        **_configured_colors("FILETYPE_COLORS", "link"),
                        "filetype": settings.FTYPES["link"],
                        "is_link": True,
                        "mimetype": guess_type("test.url")[0],
                    },
                },
                {
                    # Compiled Ink story -- an
                    # Inky "story.ink.json" export renamed to .inkj so
                    # Path(name).suffix recognizes it with zero scanner
                    # changes (see interactive_fiction/ingestion.py). No
                    # dedicated boolean column: the ingestion hook matches
                    # on this extension string directly, same as any other
                    # filetype-specific dispatch in this table.
                    "fileext": ".inkj",
                    "defaults": {
                        "generic": True,
                        **_stored_icon("pen-inkwell-icon.png"),
                        **_configured_colors("FILETYPE_COLORS", "interactive_fiction"),
                        "filetype": settings.FTYPES["interactive_fiction"],
                        "mimetype": "application/json",
                    },
                },
                {
                    # Raw (uncompiled) Ink source. Not ingested as a story —
                    # only .inkj (compiled) files are (see
                    # interactive_fiction/ingestion.py) — this entry exists
                    # so .ink files are recognized and display a matching
                    # icon in the gallery rather than falling through to the
                    # generic ".none" icon.
                    "fileext": ".ink",
                    "defaults": {
                        "generic": True,
                        **_stored_icon("pen-inkwell-icon.png"),
                        **_configured_colors("FILETYPE_COLORS", "interactive_fiction"),
                        "filetype": settings.FTYPES["text"],
                        "is_text": True,
                        "mimetype": "text/plain",
                    },
                },
                {
                    "fileext": ".dir",
                    "defaults": {
                        "generic": False,
                        **_configured_colors("FILETYPE_COLORS", "dir"),
                        **_stored_icon("1431973840_folder.png"),
                        "filetype": settings.FTYPES["dir"],
                        "is_dir": True,
                    },
                },
                {
                    "fileext": ".none",
                    "defaults": {
                        "generic": True,
                        **_stored_icon("1431973807_fileicon_bg.png"),
                        **_configured_colors("FILETYPE_COLORS", "unknown"),
                        "filetype": settings.FTYPES["unknown"],
                    },
                },
            ]
        )

        color_overrides = _configured_color_overrides({entry["fileext"] for entry in filetype_entries})

        # Process all entries
        with transaction.atomic():
            existing_rows = filetypes.objects.in_bulk()
            refreshed_rows: dict[str, filetypes] = {}
            for entry in filetype_entries:
                fileext = entry["fileext"]
                row = refreshed_rows.setdefault(fileext, existing_rows.get(fileext) or filetypes(fileext=fileext))
                for field_name, value in {**CLEARED_TYPE_FLAGS, **entry["defaults"], **color_overrides.get(fileext, {})}.items():
                    setattr(row, field_name, value)
            filetypes.objects.bulk_create(
                refreshed_rows.values(),
                update_conflicts=True,
                unique_fields=["fileext"],
                update_fields=[field.name for field in filetypes._meta.concrete_fields if not field.primary_key],
            )

        # bulk_create() sends no post_save signal, which is what reloads the copy after other writes.
        load_filetypes(force=True)

    def add_arguments(self, parser):
        """Register the --refresh-filetypes flag (informational; refresh always runs).

        Args:
            parser: The argparse parser supplied by Django.
        """
        parser.add_argument(
            "--refresh-filetypes",
            action="store_true",
            help="Add, Refresh and revise the FileType table",
        )

    def handle(self, *args, **options):
        """Run the refresh, exiting with status 1 on database errors.

        Args:
            *args: Unused positional arguments from Django.
            **options: Parsed command-line options (unused).
        """
        try:
            print("Starting to refresh all filetypes")
            self.refresh_filetypes()
            print("filetypes have been refreshed.")
        except (DatabaseError, OperationalError) as e:
            self.stderr.write(self.style.ERROR(f"Unable to update FileType database table: {e}"))
            sys.exit(1)
