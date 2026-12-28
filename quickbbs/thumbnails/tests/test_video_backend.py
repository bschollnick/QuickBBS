"""Missing-file handling in the FFmpeg video thumbnail backend."""

from __future__ import annotations

from pathlib import Path

import pytest

from thumbnails.engine.video_thumbnails import VideoBackend

pytestmark = pytest.mark.api


def test_missing_video_raises_file_not_found(tmp_path: Path) -> None:
    """A missing video raises FileNotFoundError, which marks only that file delete_pending."""
    with pytest.raises(FileNotFoundError):
        VideoBackend().process_from_file(
            str(tmp_path / "gone.mp4"),
            sizes={"small": (200, 200)},
            output_format="JPEG",
            quality=85,
        )
