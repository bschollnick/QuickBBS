"""QuickBBS on a system that has none of the macOS-only or Unix-only libraries."""

from __future__ import annotations

import multiprocessing
import os
import platform
import sys
from concurrent.futures import ProcessPoolExecutor
from importlib import import_module
from typing import cast

import pytest

pytestmark = pytest.mark.api

MISSING_LIBRARIES = ("Foundation", "AppKit", "Quartz", "objc", "AVFoundation", "CoreMedia", "CoreFoundation", "fcntl", "xattr")


def start_site_like_windows() -> dict[str, object]:
    """Load the site in this process as Windows would, and return which code it chose."""
    cast("dict[str, object]", sys.modules).update(dict.fromkeys(MISSING_LIBRARIES))
    for name in ("fork", "register_at_fork"):
        delattr(os, name)
    platform.system = lambda: "Windows"
    os.environ.pop("QUICKBBS_SERVER", None)
    os.environ["DJANGO_SETTINGS_MODULE"] = "quickbbs.settings"

    import_module("django").setup()
    import_module("cache_watcher.startup")
    engine = import_module("thumbnails.engine.engine")
    mover = import_module("frontend.file_mover_colors3")
    try:
        mover.main(None)
        mover_exit_code = None
    except SystemExit as stopped:
        mover_exit_code = stopped.code
    return {
        "backends": [engine.FastImageProcessor({"small": (8, 8)}, backend=name).current_backend for name in ("auto", "corevideo", "pdf")],
        "video information": vars(engine)["_resolve_video_info_impl"]().__module__,
        "mover exit code": mover_exit_code,
    }


def test_the_site_starts_and_uses_the_portable_code() -> None:
    """Every app loads, thumbnails use the portable backends, and the file mover stops.

    A new process is used, because this one has already imported the libraries.
    """
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as processes:
        assert processes.submit(start_site_like_windows).result(timeout=60) == {
            "backends": ["ImageBackend", "VideoBackend", "PDFBackend"],
            "video information": "thumbnails.engine.video_thumbnails",
            "mover exit code": 1,
        }
