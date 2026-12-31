"""Start-up work done by the frontend app's configuration."""

from __future__ import annotations

import pytest
from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase
from PIL import Image, ImageFile

pytestmark = pytest.mark.api


class TestPillowOptions(SimpleTestCase):
    """The Pillow options in the settings are in force once Django has started."""

    def test_options_are_applied_at_start_up(self) -> None:
        """Pillow holds the values from the settings without any further call."""
        assert Image.MAX_IMAGE_PIXELS == settings.PIL_MAX_IMAGE_PIXELS
        assert ImageFile.LOAD_TRUNCATED_IMAGES == settings.PIL_LOAD_TRUNCATED_IMAGES

    def test_ready_applies_the_options(self) -> None:
        """ready() replaces Pillow's own defaults with the values from the settings."""
        self.addCleanup(setattr, Image, "MAX_IMAGE_PIXELS", Image.MAX_IMAGE_PIXELS)
        self.addCleanup(setattr, ImageFile, "LOAD_TRUNCATED_IMAGES", ImageFile.LOAD_TRUNCATED_IMAGES)
        Image.MAX_IMAGE_PIXELS = 1
        ImageFile.LOAD_TRUNCATED_IMAGES = not settings.PIL_LOAD_TRUNCATED_IMAGES

        apps.get_app_config("frontend").ready()

        assert Image.MAX_IMAGE_PIXELS == settings.PIL_MAX_IMAGE_PIXELS
        assert ImageFile.LOAD_TRUNCATED_IMAGES == settings.PIL_LOAD_TRUNCATED_IMAGES
