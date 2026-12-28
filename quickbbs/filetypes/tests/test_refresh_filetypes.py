"""`refresh_filetypes` seeds the table from the extension lists in settings."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings

from filetypes.management.commands.refresh_filetypes import Command

pytestmark = pytest.mark.api


@override_settings(PDF_FILE_TYPES=[".pdf", ".pdfa"], BOOK_FILE_TYPES=[".epub", ".kepub"])
def test_pdf_and_book_lists_are_read() -> None:
    """An extension added to either list gets a row."""
    with patch("filetypes.management.commands.refresh_filetypes.filetypes") as model:
        Command().refresh_filetypes()
    seeded = {call.kwargs["fileext"]: call.kwargs["defaults"] for call in model.objects.update_or_create.call_args_list}
    assert seeded[".pdfa"]["is_pdf"]
    assert seeded[".kepub"]["filetype"] == seeded[".epub"]["filetype"]
