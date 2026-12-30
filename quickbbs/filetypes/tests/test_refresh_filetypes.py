"""`refresh_filetypes` seeds the table from the extension lists in settings."""

from __future__ import annotations

import os
from typing import Any
from unittest import mock

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings

from filetypes import models as filetypes_models
from filetypes.management.commands.refresh_filetypes import CLEARED_TYPE_FLAGS
from filetypes.models import filetypes, load_filetypes

pytestmark = pytest.mark.api


class TestRefreshFiletypes(TestCase):
    """The rows the command writes, and the in-memory copy it leaves."""

    @classmethod
    def tearDownClass(cls) -> None:
        # The rows roll back, but the in-memory copy does not.
        super().tearDownClass()
        load_filetypes(force=True)

    @override_settings(PDF_FILE_TYPES=[".pdf", ".pdfa"], BOOK_FILE_TYPES=[".epub", ".kepub"])
    def test_pdf_and_book_lists_are_read(self) -> None:
        """An extension added to either list gets a row, and is in memory at once."""
        call_command("refresh_filetypes")
        assert filetypes.return_filetype(".pdfa").is_pdf
        assert filetypes.return_filetype(".kepub").filetype == filetypes.return_filetype(".epub").filetype

    def test_moved_extension_loses_its_former_flag(self) -> None:
        """An extension moved from the archive list to the text list is no longer an archive."""
        assert filetypes.objects.get(fileext=".cbz").is_archive
        with override_settings(ARCHIVE_FILE_TYPES=[".zip"], TEXT_FILE_TYPES=[".txt", ".cbz"]):
            call_command("refresh_filetypes")
        moved = filetypes.objects.get(fileext=".cbz")
        assert moved.is_text
        assert not moved.is_archive

    def test_links(self) -> None:
        """Both link types are links; .link is shown with its stock icon and is not an image."""
        link, alias = filetypes.objects.get(fileext=".link"), filetypes.objects.get(fileext=".alias")
        assert (link.is_link, link.generic, link.is_image) == (True, True, False)
        assert (alias.is_link, alias.generic, alias.is_image) == (True, False, True)

    def test_markdown_entry_wins_over_text_entry(self) -> None:
        """An extension in both the text and the markdown list is markdown."""
        markdown = filetypes.objects.get(fileext=".md")
        assert markdown.is_markdown
        assert not markdown.is_text

    def test_fields_without_a_value_and_other_rows_are_kept(self) -> None:
        """An icon set by hand on an image type stays, and so does a row that is in no list."""
        filetypes.objects.filter(fileext=".jpg").update(icon_filename="chosen.png")
        filetypes.objects.create(fileext=".extra", color="123456")
        call_command("refresh_filetypes")
        assert filetypes.objects.get(fileext=".jpg").icon_filename == "chosen.png"
        assert filetypes.objects.get(fileext=".extra").color == "123456"

    def test_category_color_applies_to_all_its_extensions(self) -> None:
        """A changed category color reaches each extension of that category and no other."""
        with override_settings(FILETYPE_COLORS={**settings.FILETYPE_COLORS, "image": ("111111", "222222")}):
            call_command("refresh_filetypes")
        recolored = filetypes.objects.filter(color="111111", dark_bg_color="222222").values_list("fileext", flat=True)
        assert set(recolored) == set(settings.GRAPHIC_FILE_TYPES)

    def test_override_applies_to_one_extension(self) -> None:
        """An overridden extension gets its own colors, also when it has two entries, until the override is removed."""
        category_color = settings.FILETYPE_COLORS["markdown"][0]
        with override_settings(FILETYPE_COLOR_OVERRIDES={".md": ("111111", "222222")}):
            call_command("refresh_filetypes")
        assert list(filetypes.objects.filter(color="111111", dark_bg_color="222222").values_list("fileext", flat=True)) == [".md"]
        call_command("refresh_filetypes")
        assert filetypes.objects.get(fileext=".md").color == category_color

    def test_wrong_color_settings_stop_the_command(self) -> None:
        """The message names the setting and the key, and no row changes."""
        filetypes.objects.filter(fileext=".jpg").update(color="123456")
        without_image = {category: colors for category, colors in settings.FILETYPE_COLORS.items() if category != "image"}
        wrong_settings: list[tuple[dict[str, Any], str]] = [
            ({"FILETYPE_COLORS": without_image}, "FILETYPE_COLORS.*image"),
            ({"FILETYPE_COLORS": {**settings.FILETYPE_COLORS, "image": ("#FAEBF4", "4A253E")}}, "FILETYPE_COLORS.*image"),
            ({"FILETYPE_COLOR_OVERRIDES": {".gif": ("FAEBF4",)}}, "FILETYPE_COLOR_OVERRIDES.*gif"),
            ({"FILETYPE_COLOR_OVERRIDES": {".gif": "FAEBF4"}}, "FILETYPE_COLOR_OVERRIDES.*gif"),
            ({"FILETYPE_COLOR_OVERRIDES": {"GIF": ("FAEBF4", "4A253E")}}, "not registered: GIF"),
        ]
        for wrong_setting, message in wrong_settings:
            with self.subTest(setting=wrong_setting), override_settings(**wrong_setting), self.assertRaisesRegex(CommandError, message):
                call_command("refresh_filetypes")
        assert filetypes.objects.get(fileext=".jpg").color == "123456"

    def test_table_is_reloaded_once(self) -> None:
        """The in-memory copy is loaded once per run, after the rows are written."""
        with mock.patch.object(filetypes_models.logger, "info") as log_info:
            call_command("refresh_filetypes")
        log_info.assert_called_once()

    def test_database_error_ends_the_command_with_status_1(self) -> None:
        """A failed write is reported and changes no row."""
        filetypes.objects.filter(fileext=".jpg").update(color="123456")
        with mock.patch.object(filetypes.objects, "bulk_create", side_effect=DatabaseError("boom")), self.assertRaises(SystemExit) as stopped:
            call_command("refresh_filetypes", stderr=mock.Mock())
        assert stopped.exception.code == 1
        assert filetypes.objects.get(fileext=".jpg").color == "123456"

    def test_icon_names_match_the_files_exactly(self) -> None:
        """Each icon name has the same letter case as its file, as a case-sensitive disk requires."""
        icon_files = set(os.listdir(settings.ICONS_PATH))
        for fileext, icon_filename in filetypes.objects.exclude(icon_filename="").values_list("fileext", "icon_filename"):
            with self.subTest(fileext=fileext):
                assert icon_filename in icon_files


def test_cleared_flags_are_the_type_flags() -> None:
    """The cleared columns include the type flags and exclude generic, which every entry sets."""
    assert {"is_image", "is_link", "is_text"} <= CLEARED_TYPE_FLAGS.keys()
    assert "generic" not in CLEARED_TYPE_FLAGS
    assert not any(CLEARED_TYPE_FLAGS.values())
