"""Django app configuration for the frontend app."""

from __future__ import annotations

from django.apps import AppConfig
from django.conf import settings
from PIL import Image, ImageFile


class FrontendConfig(AppConfig):
    """Configuration for frontend app."""

    name = "frontend"

    def ready(self) -> None:
        """Apply the Pillow options from the settings to the whole process."""
        Image.MAX_IMAGE_PIXELS = settings.PIL_MAX_IMAGE_PIXELS
        ImageFile.LOAD_TRUNCATED_IMAGES = settings.PIL_LOAD_TRUNCATED_IMAGES
        print("I'm ready and starting")
