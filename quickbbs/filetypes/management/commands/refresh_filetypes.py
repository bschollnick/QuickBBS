"""Management command that seeds the filetypes table."""

import pathlib
import sys
from mimetypes import guess_type

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import DatabaseError, OperationalError

from filetypes.models import filetypes


class Command(BaseCommand):
    """Seed or refresh the filetypes table from the extension lists in settings."""

    help = "Add, refresh, and revise the FileType table from settings extension lists"

    def refresh_filetypes(self):
        """Upsert one filetypes row per extension defined in settings.

        Builds entries from the settings lists (MOVIE_FILE_TYPES,
        GRAPHIC_FILE_TYPES, AUDIO/ARCHIVE/HTML/TEXT/MARKDOWN/LINK/PDF/BOOK
        lists, plus special .link/.inkj/.ink/.dir/.none entries) and applies each
        via update_or_create keyed on fileext. Fields not present in an
        entry's defaults are left untouched on existing rows.
        """
        # Build list of filetype entries
        filetype_entries = []

        # Movie file types
        for ext in settings.MOVIE_FILE_TYPES:
            mimetype = guess_type(f"test.{ext}")[0]
            filetype_entries.append(
                {
                    "fileext": ext,
                    "defaults": {
                        "generic": False,
                        "icon_filename": "MovieIcon100.jpg",
                        "color": "CCCCCC",
                        "dark_bg_color": "2E2E2E",
                        "filetype": settings.FTYPES["movie"],
                        "is_movie": True,
                        "mimetype": mimetype,
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "MovieIcon100.jpg").read_bytes(),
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
                        "icon_filename": "MovieIcon100.jpg",
                        "color": "CCCCCC",
                        "dark_bg_color": "2E2E2E",
                        "filetype": settings.FTYPES["audio"],
                        "is_audio": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "MovieIcon100.jpg").read_bytes(),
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
                        "icon_filename": "1431973824_compressed.png",
                        "color": "b2dece",
                        "dark_bg_color": "004A38",
                        "filetype": settings.FTYPES["archive"],
                        "is_archive": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "1431973824_compressed.png").read_bytes(),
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
                        "icon_filename": "1431973779_html.png",
                        "color": "fef7df",
                        "dark_bg_color": "443600",
                        "filetype": settings.FTYPES["html"],
                        "is_html": True,
                        "is_text": False,
                        "mimetype": guess_type(f"test.{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "1431973779_html.png").read_bytes(),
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
                        "color": "FAEBF4",
                        "dark_bg_color": "4A253E",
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
                        "icon_filename": "1431973815_text.PNG",
                        "color": "FAEBF4",
                        "dark_bg_color": "4A253E",
                        "filetype": settings.FTYPES["image"],
                        "is_text": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "1431973815_text.PNG").read_bytes(),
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
                        "icon_filename": "1431973815_text.PNG",
                        "color": "FAEBF4",
                        "dark_bg_color": "4A253E",
                        "filetype": settings.FTYPES["image"],
                        "is_markdown": True,
                        "is_text": False,
                        "mimetype": guess_type(f"test.{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "1431973815_text.PNG").read_bytes(),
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
                        "icon_filename": "redirecting-link.png",
                        "color": "FDEDB1",
                        "dark_bg_color": "544500",
                        "filetype": settings.FTYPES["link"],
                        "is_link": True,
                        "is_image": True,
                        "mimetype": guess_type(f"test.{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "redirecting-link.PNG").read_bytes(),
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
                        "color": "FDEDB1",
                        "dark_bg_color": "544500",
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
                        "icon_filename": "epub-logo.gif",
                        "color": "FDEDB1",
                        "dark_bg_color": "544500",
                        "filetype": settings.FTYPES["epub"],
                        "mimetype": guess_type(f"test{ext}")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "epub-logo.gif").read_bytes(),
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
                        "icon_filename": "redirecting-link.png",
                        "color": "FDEDB1",
                        "dark_bg_color": "544500",
                        "filetype": settings.FTYPES["link"],
                        "is_link": True,
                        "mimetype": guess_type("test.url")[0],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "redirecting-link.PNG").read_bytes(),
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
                        "icon_filename": "pen-inkwell-icon.png",
                        "color": "FDEDB1",
                        "dark_bg_color": "544500",
                        "filetype": settings.FTYPES["interactive_fiction"],
                        "mimetype": "application/json",
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "pen-inkwell-icon.png").read_bytes(),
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
                        "icon_filename": "pen-inkwell-icon.png",
                        "color": "FDEDB1",
                        "dark_bg_color": "544500",
                        "filetype": settings.FTYPES["text"],
                        "is_text": True,
                        "mimetype": "text/plain",
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "pen-inkwell-icon.png").read_bytes(),
                    },
                },
                {
                    "fileext": ".dir",
                    "defaults": {
                        "generic": False,
                        "color": "DAEFF5",
                        "dark_bg_color": "003D4B",
                        "icon_filename": "1431973840_folder.png",
                        "filetype": settings.FTYPES["dir"],
                        "is_dir": True,
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "1431973840_folder.png").read_bytes(),
                    },
                },
                {
                    "fileext": ".none",
                    "defaults": {
                        "generic": True,
                        "icon_filename": "1431973807_fileicon_bg.png",
                        "color": "FFFFFF",
                        "dark_bg_color": "2E2E2E",
                        "filetype": settings.FTYPES["unknown"],
                        "thumbnail": pathlib.Path(settings.ICONS_PATH, "1431973807_fileicon_bg.png").read_bytes(),
                    },
                },
            ]
        )

        # Process all entries
        for entry in filetype_entries:
            filetypes.objects.update_or_create(
                fileext=entry["fileext"],
                defaults=entry["defaults"],
            )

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
