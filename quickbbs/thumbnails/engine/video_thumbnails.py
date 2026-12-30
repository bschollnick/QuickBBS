"""FFMPEG backend for video thumbnail generation."""

import io
from fractions import Fraction
from pathlib import Path
from typing import Any

import ffmpeg
from PIL import Image

from .base import AbstractBackend, ThumbnailResult
from .exceptions import VideoProcessingError
from .pil_thumbnails import ImageBackend


class VideoBackend(AbstractBackend):
    """FFMPEG backend for video thumbnail generation.

    Uses ffmpeg-python to extract frames from video files and processes
    them using the PIL backend for thumbnail generation.
    Includes optimization for backend reuse.

    Example:
        >>> backend = VideoBackend()
        >>> thumbs = backend.process_from_file(
        ...     "/albums/clips/sample.mp4",
        ...     sizes={"small": (200, 200), "large": (1024, 1024)},
        ...     output_format="JPEG",
        ...     quality=85,
        ... )
        >>> sorted(thumbs.images), thumbs.format
        (['large', 'small'], 'JPEG')
    """

    __slots__ = ("_image_backend",)

    def __init__(self):
        # Cache ImageBackend instance for reuse
        self._image_backend = ImageBackend()

    def process_from_file(
        self,
        file_path: str,
        sizes: dict[str, tuple[int, int]],
        output_format: str,
        quality: int,
    ) -> ThumbnailResult:
        """
        Process a video file and generate thumbnails from a frame at its midpoint.

        Extracts a single frame at half the video's duration via FFmpeg, then
        resizes it to each requested size using the PIL image backend.

        Args:
            file_path: Path to the video file.
            sizes: Dictionary mapping size names to (width, height) tuples.
            output_format: Output format (JPEG, PNG, WEBP).
            quality: Image quality (1-100).

        Returns:
            The thumbnails, keyed by size name, in `output_format`, with the
            video's duration in seconds.

        Raises:
            FileNotFoundError: If the video file does not exist.
            VideoProcessingError: If FFmpeg cannot probe the file or extract a frame.
        """
        # ffprobe reports a missing file as ffmpeg.Error, the same as an unreadable one.
        if not Path(file_path).exists():
            raise FileNotFoundError(f"Video file not found: {file_path}")
        video_data = read_video_info(file_path)
        capture_time = int(video_data["duration"] / 2)  # Capture at half the duration
        thumbnail = _generate_thumbnail_to_pil(file_path, time_offset=capture_time)
        images = self._image_backend.render_sizes(thumbnail, sizes, output_format, quality)
        return ThumbnailResult(images, output_format, duration=video_data["duration"])

    def process_from_memory(
        self,
        source_bytes: bytes,
        sizes: dict[str, tuple[int, int]],
        output_format: str,
        quality: int,
    ) -> ThumbnailResult:
        """
        Process an image from memory and generate thumbnails.

        Args:
            source_bytes: Image data as bytes.
            sizes: Dictionary mapping size names to (width, height) tuples.
            output_format: Output format (JPEG, PNG, WEBP).
            quality: Image quality (1-100).

        Returns:
            The thumbnails, keyed by size name, in `output_format`.
        """
        with Image.open(io.BytesIO(source_bytes)) as img:
            return ThumbnailResult(self._image_backend.render_sizes(img, sizes, output_format, quality), output_format)

    def process_data(
        self,
        pil_image: Image.Image,
        sizes: dict[str, tuple[int, int]],
        output_format: str,
        quality: int,
    ) -> ThumbnailResult:
        """
        Process a PIL Image object and generate thumbnails.

        Args:
            pil_image: PIL Image object to process.
            sizes: Dictionary mapping size names to (width, height) tuples.
            output_format: Output format (JPEG, PNG, WEBP).
            quality: Image quality (1-100).

        Returns:
            The thumbnails, keyed by size name, in `output_format`.
        """
        img_copy = pil_image.copy()
        return ThumbnailResult(self._image_backend.render_sizes(img_copy, sizes, output_format, quality), output_format)


def _generate_thumbnail_to_pil(video_path: str | Path, time_offset: str | int = "00:00:10") -> Image.Image:
    """
    Extract one frame from a video file as a PIL Image, at the video's own size.

    FFmpeg turns the frame upright when the video is stored rotated.

    Args:
        video_path: Path to the input video file.
        time_offset: Time position of the frame (HH:MM:SS string, or
            seconds as an int).

    Returns:
        PIL Image object of the extracted video frame.

    Raises:
        VideoProcessingError: If FFmpeg exits with an error or produces no
            frame data (e.g. missing file, corrupt stream, seek past the
            last frame).
    """
    try:
        process = (
            ffmpeg.input(str(video_path), ss=time_offset)
            .output("pipe:", vframes=1, format="image2", vcodec="mjpeg", qscale=2)
            .run_async(pipe_stdout=True, pipe_stderr=True, quiet=True)
        )

        # Read the raw image data
        raw_data, stderr = process.communicate()

        if process.returncode != 0:
            raise VideoProcessingError(
                f"FFmpeg error: {stderr.decode(errors='replace')}",
                file_path=str(video_path),
            )

        # FFmpeg can exit 0 without emitting a frame (corrupt stream, seek past
        # the last decodable frame). Raise with ffmpeg's stderr instead of
        # letting PIL fail on empty bytes with a misleading
        # "cannot identify image file <_io.BytesIO>" error.
        if not raw_data:
            raise VideoProcessingError(
                f"FFmpeg produced no frame data: {stderr.decode(errors='replace')}",
                file_path=str(video_path),
            )

        # Create PIL Image from JPEG data
        image = Image.open(io.BytesIO(raw_data))

        return image

    except ffmpeg.Error as e:
        raise VideoProcessingError(f"FFmpeg error: {e}", file_path=str(video_path)) from e


def read_video_info(video_path: str) -> dict[str, Any]:
    """
    Get basic information about a video file using ffprobe.

    Args:
        video_path: Path to the video file.

    Returns:
        Dictionary with keys 'duration' (float seconds), 'width', 'height'
        (ints), 'fps' (float), 'codec' (codec name string), and 'format'
        (container format string).

    Raises:
        VideoProcessingError: If the ffprobe call fails or the file contains
            no video stream.

    Example:
        >>> info = read_video_info("/albums/clips/sample.mp4")
        >>> info["duration"], info["codec"]
        (66.7, 'h264')
    """
    try:
        probe = ffmpeg.probe(str(video_path))
        video_stream = next(
            (stream for stream in probe["streams"] if stream["codec_type"] == "video"),
            None,
        )

        if video_stream is None:
            raise VideoProcessingError("No video stream found", file_path=str(video_path))

        fps_fraction = Fraction(video_stream["r_frame_rate"])

        info = {
            "duration": float(probe["format"]["duration"]),
            "width": int(video_stream["width"]),
            "height": int(video_stream["height"]),
            "fps": float(fps_fraction),
            "codec": video_stream["codec_name"],
            "format": probe["format"]["format_name"],
        }

        return info

    except ffmpeg.Error as e:
        raise VideoProcessingError(f"Error getting video info: {e}", file_path=str(video_path)) from e
