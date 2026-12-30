"""Missing files and rotated videos in the FFmpeg video thumbnail backend."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import ffmpeg
import pytest
from PIL import Image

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


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_a_rotated_video_is_upright_without_black_bars(tmp_path: Path) -> None:
    """A landscape video marked as rotated gives a portrait thumbnail filled by the picture."""
    plain, rotated = tmp_path / "plain.mp4", tmp_path / "rotated.mp4"
    source = ffmpeg.input("color=white:size=320x180:rate=10:duration=1", f="lavfi")
    source.output(str(plain), pix_fmt="yuv420p").run(quiet=True)
    ffmpeg.input(str(plain), display_rotation=90).output(str(rotated), c="copy").run(quiet=True)

    result = VideoBackend().process_from_file(str(rotated), sizes={"small": (200, 200)}, output_format="JPEG", quality=85)

    with Image.open(io.BytesIO(result.images["small"])) as thumbnail:
        assert thumbnail.height > thumbnail.width
        dark_pixels = sum(thumbnail.convert("L").histogram()[:200])
        assert dark_pixels == 0
