"""Application-specific settings and configuration for QuickBBS."""

import os
import re
from pathlib import Path

# Directory thumbnail priority filenames (without extensions)
# Files matching these names will be prioritized when selecting thumbnails for directories
DIRECTORY_COVER_NAMES = ["cover", "title"]

# When True, gallery browsing, search, thumbnails, and downloads require an
# authenticated user (see quickbbs.common.require_login_if_configured).
# Anonymous users are redirected to LOGIN_URL. Login/logout/admin/static
# asset routes are always reachable regardless of this setting.
# When True, files and thumbnails are also sent as "Cache-Control: private",
# so a proxy or other shared cache does not keep copies of them.
QUICKBBS_REQUIRE_LOGIN = False
SITE_NAME = "The Gallery"

# Header/navbar logo image, as (filename, width, height). Path is web-relative,
# served from resources/images (see RESOURCES_PATH / IMAGES_PATH below).
# Defaults to an existing icon; replace resources/images/open_folder_yellow.png
# or point this at your own file. Width/height are the rendered display size.
#
# Alternative site headers:
#
# SITE_HEADER_IMAGE_SETTINGS = ("/resources/images/open_folder_yellow.png", 50, 30)
# SITE_HEADER_IMAGE_SETTINGS = ("/resources/images/qbbs_logo_blue.png", 50, 30)
# SITE_HEADER_IMAGE_SETTINGS = ("/resources/images/qbbs_logo_purple.png", 50, 30)
SITE_HEADER_IMAGE_SETTINGS = ("/resources/images/qbbs_logo_brush.png", 60, 40)

GALLERY_ITEMS_PER_PAGE = 30
SEARCH_ITEMS_PER_PAGE = 30

# Default address for `manage.py runserver`, `runserver_plus` and the
# start_*.sh scripts. An address given on the command line wins.
SERVER_IP = "0.0.0.0"
SERVER_PORT = 8888

# NOTE: possible dead path -- no consumer found outside this file
# (searched every file type across the repo, 2026-09-17). Commented out
# rather than deleted in case a deployment script or an unsearched
# consumer still expects it. Delete once that is confirmed.
# PRELOAD = ["/albums", "/albums/hentai_idea"]

# The installation root: the directory holding `quickbbs/`, `resources/`
# and `Albums/`. Derived from this file's own location rather than written
# out, so a checkout works wherever it sits -- the previous absolute path
# also had the wrong case (`Support-8TB`, `gallery`), which macOS forgives
# and Linux does not.
#
# QUICKBBS_SERVER_PATH overrides it, for a deployment that keeps its
# content somewhere other than beside the code.
# Path() gives the override this system's separators and no trailing one.
SERVER_PATH = str(Path(os.environ.get("QUICKBBS_SERVER_PATH") or Path(__file__).resolve().parent.parent.parent))
ALBUMS_PATH = f"{SERVER_PATH}"
RESOURCES_PATH = f"{SERVER_PATH}/resources"
ICONS_PATH = f"{RESOURCES_PATH}/images"

# NOTE: possible dead paths -- each of the eight below was searched for
# across every file type in the repository (2026-09-17) and has no
# consumer outside this file. Icons are served from the thumbnail column of
# the filetypes table, which refresh_filetypes fills from `ICONS_PATH`.
#
# Commented out rather than deleted: a deployment script, a systemd unit
# or an operator's own tooling could still read one, and none of that is
# in this repository to search. Delete once that is ruled out.
#
# Note THUMBNAILS_PATH and STATIC_PATH are unused only as *settings* --
# both directories are real and in use; Django reaches them by other
# names (STATIC_ROOT, and the thumbnail blob column respectively).
# SERVERLOG = f"{SERVER_PATH}/logs/server.log"
# THUMBNAILS_PATH = f"{SERVER_PATH}/thumbnails"
# STATIC_PATH = f"{SERVER_PATH}/quickbbs/static"
# TEMPLATES_PATH = f"{RESOURCES_PATH}/templates"   # points at a directory that does not exist
# IMAGES_PATH = f"{RESOURCES_PATH}/images"
# JAVASCRIPT_PATH = f"{RESOURCES_PATH}/javascript"
# CSS_PATH = f"{RESOURCES_PATH}/css"
# FONTS_PATH = f"{RESOURCES_PATH}/fonts"


# When False, /accounts/signup/ shows "Sign Up Closed" and creates no account.
# Existing accounts can still sign in, and the admin can still add users.
REGISTRATION_OPEN = True

# Past this point be dragons - these are internal settings that should not be modified without understanding what the change will do.

#             ___====-_  _-====___
#        _--^^^#####//      \\#####^^^--_
#     _-^##########// (    ) \\##########^-_
#    -############//  |\^^/|  \\############-
#  _/############//   (@::@)   \\############\_
# /#############((     \\//     ))#############\
# -###############\\    (oo)    //###############-
# -#################\\  / VV \  //#################-
# -##################\\/      \//##################-
# _#/|##########/\######(   )######/\##########|\#_
# |/ |#/\#/\#/\/  \#/\##\  /##/\#/  \/\#/\#/\#| \|
# `  |/  V  V  `   V  \# \/ #/  V   '  V  V  \|  '
#     `   `  `      `   /  \   '      '  '   '
#                      (  )
#                     /    \
#                    /      \
#                   /        \
#               HERE BE DRAGONS

# Thumbnail size presets (width, height) used by the thumbnail generation system
# "small" is used for gallery grid thumbnails, "medium" for lightbox previews,
# "large" for full-screen viewing, "unknown" is the fallback
IMAGE_SIZE = {
    "small": (200, 200),
    "medium": (740, 740),
    "large": (1024, 1024),
    "unknown": (200, 200),
}

# PIL/Pillow Configuration
PIL_MAX_IMAGE_PIXELS = None  # Disable decompression bomb warning
PIL_LOAD_TRUNCATED_IMAGES = True  # Allow loading truncated images

# Thumbnail Quality Settings (1-100, where 100 is highest quality)
PIL_IMAGE_QUALITY = 85  # Quality for PIL/Pillow thumbnail generation
# CORE_IMAGE_QUALITY is NOT currently used by the runtime — thumbnail generation
# always passes PIL_IMAGE_QUALITY regardless of backend. Retained as the historical
# calibration reference for SMALL_THUMBNAIL_SAFEGUARD_SIZE (all-white JPEGs at q=55).
CORE_IMAGE_QUALITY = 55  # Quality for Core Image thumbnail generation (macOS)

# Master switch for the macOS hardware-accelerated thumbnail backends:
# CoreImage (images), AVFoundation (videos), PDFKit (PDFs).
# When False, the cross-platform backends are used instead (PIL, FFmpeg, PyMuPDF).
# Default False pending the GPU memory investigation documented in
# NOTE: backend instances are cached per-process on first use — changing this
# setting requires restarting the web server and taskrunner.
MACINTOSH_OPTIMIZATIONS = True

# Creation-time all-white thumbnail detection (GPU-corruption safeguard).
# When True, every freshly generated small thumbnail below
# SMALL_THUMBNAIL_SAFEGUARD_SIZE is decoded and checked for all-white pixels;
# detections are logged AND printed to the console, and the thumbnail is
# regenerated once via the cross-platform backend for that file type.
# Independent of MACINTOSH_OPTIMIZATIONS so it can be used to audit either path.
# Applies ONLY to thumbnail creation — the offline repair scan
# (manage.py scan --verify_thumbnails) always checks for all-white thumbnails
# regardless of this setting.
MAC_OPTIMIZATION_WHITECHECK = False

# All-white corruption detection threshold (bytes)
# Thumbnails with small_thumb blob size below this value are suspected GPU corruption
# and will be validated with PIL. All-white JPEGs at 200x200 q=55 are ~1303 bytes;
# real photo thumbnails are typically 3-15KB+.
SMALL_THUMBNAIL_SAFEGUARD_SIZE = 2500

# ALIAS_MAPPING (macOS alias or Windows shortcut target -> gallery path overrides) is imported from
# secrets.py, since the mapped paths are specific to this deployment's drives.
from quickbbs.secrets import (  # noqa: E402  # pylint: disable=wrong-import-position,unused-import
    ALIAS_MAPPING,
)

# Set to True to enable hit/miss tracking on LRU caches for performance analysis
# When enabled, caches use MonitoredLRUCache which tracks hits/misses/hit_rate
# Check stats in Django shell: print(directoryindex_cache.stats())
CACHE_MONITORING = True

# Minimum seconds between cache-statistics snapshots (snapshot_cache_statistics
# in tasks.py). Counters are cumulative in-memory, so throttling only delays how
# fresh the cache_statistics_tracking rows are — no hits/misses are lost.
#
# The table needs no row cap: cache_name is unique, so it holds exactly one row
# per registered cache, and reconcile_cache_statistics_rows() (run once at
# startup) drops rows for caches that are no longer registered.
SNAPSHOT_MIN_INTERVAL = 60

# LRU cache size constants - maximum number of entries each cache will hold
# When a cache is full, the least recently used entry is evicted
# Increase sizes if monitoring shows hit rates below 80%
DIRECTORYINDEX_CACHE_SIZE = 750  # DirectoryIndex lookups by SHA256 (directoryindex.py)
GET_VIEW_URL_CACHE_SIZE = 500  # DirectoryIndex.get_view_url() results (directoryindex.py)
DISTINCT_FILES_CACHE_SIZE = 500  # Distinct file SHA lists per directory+sort (directoryindex.py)
ALL_FILES_SHAS_CACHE_SIZE = 500  # Non-distinct file SHA lists per directory+sort (directoryindex.py)
DIR_COUNTS_CACHE_SIZE = 750  # Subdirectory counts per directory (cache_registry.py / directoryindex.py)
FILE_COUNTS_CACHE_SIZE = 750  # File counts per directory (cache_registry.py / directoryindex.py)
SIBLING_DIRS_CACHE_SIZE = 500  # Ordered sibling-directory lists per parent+sort (cache_registry.py / directoryindex.py)
FILEINDEX_CACHE_SIZE = 250  # FileIndex lookups by SHA256 (fileindex.py)
FILEINDEX_DOWNLOAD_CACHE_SIZE = 250  # FileIndex download lookups by SHA256 (fileindex.py)
LAYOUT_MANAGER_CACHE_SIZE = 500  # Gallery page layout results (managers.py)
WEBPATHS_CACHE_SIZE = 500  # Full path to web path conversions (utilities.py)
BREADCRUMBS_CACHE_SIZE = 400  # Breadcrumb navigation lists (utilities.py)
DIRECTORY_SHA_CACHE_SIZE = 1000  # Directory SHA256 hash computations (common.py)
NORMALIZED_PATHS_CACHE_SIZE = 1000  # Normalized path lookups (common.py)
ENCODING_CACHE_SIZE = 1000  # Text file encoding detection results (fileindex.py)
ALIAS_CACHE_SIZE = 250  # macOS alias resolution results (fileindex.py)

# TTL cache settings
USER_PREF_CACHE_SIZE = 64  # Max cached user preference lookups (views.py)
USER_PREF_CACHE_TTL = 10  # Seconds before user preference cache entries expire
THUMBNAIL_ENQUEUE_DEBOUNCE_SIZE = 2000  # Max SHA256s tracked as "recently enqueued" (views.py)
THUMBNAIL_ENQUEUE_DEBOUNCE_TTL = 60  # Seconds before a SHA256 can be re-enqueued

# HTTP Cache-Control header settings
HTTP_CACHE_MAX_AGE = 300  # seconds (5 minutes) for file response Cache-Control headers

# Search and view limits
DEFAULT_SORT_ORDER = 0  # Default sort order index (maps to SORT_MATRIX keys)
MAX_SEARCH_RESULTS = 10000  # Maximum directories + files one search returns; directories count first
THUMBNAIL_BATCH_LIMIT = 100  # Maximum thumbnails to enqueue per gallery page load
ITEM_VIEW_THUMBNAIL_BATCH_LIMIT = 50  # Maximum thumbnails to enqueue per item view

# Text file display limits
ENCODING_DETECT_READ_SIZE = 4096  # Bytes to read for charset detection
MAX_TEXT_FILE_DISPLAY_SIZE = 1024 * 1024  # Maximum text file size to display (1MB)

# Watchdog / cache watcher timers
EVENT_PROCESSING_DELAY = 5  # seconds - debounce delay for batching filesystem events
WATCHDOG_RESTART_INTERVAL = 14400  # seconds (4 hours) between watchdog restarts
WATCHER_RETRY_INTERVAL = 300  # seconds (5 minutes) between attempts to start the watcher while another server has it
WATCHER_STARTUP_TIMEOUT = 1800  # seconds (30 minutes) without a watcher before the server stops itself
TASK_RETAIN_DAYS = 3  # Days to retain completed/failed task records in ScheduledTask table

# Directory traversal and bulk operation limits
MAX_DIRECTORY_DEPTH = 15  # Maximum parent directory traversal depth
DIRECTORY_SYNC_BATCH_SIZE = 250  # Batch size for bulk_update during directory sync

# SHA256 parallel processing configuration
SHA256_MAX_WORKERS = 3  # Files read and hashed at the same time (threads)
SHA256_PARALLEL_THRESHOLD = 5  # Minimum file count to use parallel processing

# PostgreSQL maintenance thresholds
# Dead-to-live tuple ratio that flags a table as needing a vacuum. Shared by
# the admin index vacuum-candidates widget and the weekly_vacuum_check
# periodic task (both call quickbbs.tasks.get_vacuum_candidates) so the two
# agree on what counts as "needs a vacuum".
VACUUM_DEAD_RATIO_THRESHOLD = 0.15  # 15%, triggers before autovacuum's default 20%
VACUUM_MIN_LIVE_ROWS = 1000  # Minimum live row count before a table is considered

# Batch sizes for database and I/O operations
# These values are optimized for typical directory/file counts in gallery operations
BATCH_SIZES = {
    "db_read": 500,  # Reading file/directory records from database
    "db_write": 250,  # Writing/updating records to database
    "file_io": 100,  # File system operations (stat, hash calculation)
}

# Lazy builder for cover image Q object — avoids importing django.db.models.Q at settings time.
# Built once on first access and cached.
_DIRECTORY_COVER_QUERIES = None


def get_directory_cover_queries():
    """Return Q object for matching directory cover images (lazy-built, cached).

    Returns:
        Q object matching files where the name (without extension) matches any DIRECTORY_COVER_NAMES
    """
    global _DIRECTORY_COVER_QUERIES
    if _DIRECTORY_COVER_QUERIES is None:
        from django.db.models import Q

        q = Q()
        for cover_name in DIRECTORY_COVER_NAMES:
            # Case-insensitive regex match: filename starts with cover_name followed by dot
            q |= Q(name__iregex=rf"^{re.escape(cover_name)}\.")
        _DIRECTORY_COVER_QUERIES = q
    return _DIRECTORY_COVER_QUERIES


#
#   ┌──────────────────────────────────────────────────────────────────────────────┐
#   │ FILETYPE DEFINITIONS - FOR refresh_filetypes COMMAND ONLY                    │
#   ├──────────────────────────────────────────────────────────────────────────────┤
#   │ These lists are ONLY used by the `manage.py refresh_filetypes` command      │
#   │ to seed/update the `filetypes` database table.                              │
#   │                                                                              │
#   │ ⚠️  IMPORTANT: The Django application does NOT use these lists directly!     │
#   │    All filetype decisions are made by querying the `filetypes` table.       │
#   │                                                                              │
#   │ To add support for a new file type:                                         │
#   │   1. Add the extension to the appropriate list below                        │
#   │   2. Run: python manage.py refresh_filetypes                                │
#   │   3. The extension will be added to the database and recognized by the app  │
#   └──────────────────────────────────────────────────────────────────────────────┘
#
GRAPHIC_FILE_TYPES = [".bmp", ".gif", ".jpg", ".jpeg", ".png", ".webp"]
PDF_FILE_TYPES = [
    ".pdf",
]
RAR_FILE_TYPES = [".cbr", ".rar"]
ZIP_FILE_TYPES = [".cbz", ".zip"]
HTML_FILE_TYPES = [".html", ".htm"]
TEXT_FILE_TYPES = [".txt", ".markdown", ".md", ".text"]
MOVIE_FILE_TYPES = [
    ".mp4",
    ".mpg",
    ".mpg4",
    ".mpeg",
    ".mpeg4",
    ".wmv",
    ".flv",
    ".avi",
    ".m4v",
]
AUDIO_FILE_TYPES = [
    ".mp3",
]
BOOK_FILE_TYPES = [
    ".epub",
]
MARKDOWN_FILE_TYPES = [
    ".markdown",
    ".md",
]

# .link has its own entry in refresh_filetypes, because it is shown with its stock icon.
LINK_FILE_TYPES = [".alias", ".lnk"]

ARCHIVE_FILE_TYPES = RAR_FILE_TYPES + ZIP_FILE_TYPES

# NOTE: no code reads this. refresh_filetypes reads the separate lists above,
# because each list has its own icon, color and flags.
# Combined list of all supported file types (duplicates removed, sorted)
# ALL_SUPPORTED_FILETYPES = sorted(
#     set(
#         GRAPHIC_FILE_TYPES
#         + PDF_FILE_TYPES
#         + RAR_FILE_TYPES
#         + ZIP_FILE_TYPES
#         + HTML_FILE_TYPES
#         + TEXT_FILE_TYPES
#         + MOVIE_FILE_TYPES
#         + AUDIO_FILE_TYPES
#         + BOOK_FILE_TYPES
#         + MARKDOWN_FILE_TYPES
#         + LINK_FILE_TYPES
#     )
# )

# Filetype category mapping - maps human-readable category names to numeric IDs
# Used by the refresh_filetypes management command to seed the filetypes database table
FTYPES = {
    "unknown": 0,
    "dir": 1,
    "pdf": 2,
    "archive": 3,
    "image": 4,
    "movie": 5,
    "text": 6,
    "html": 7,
    "epub": 8,
    "flash": 9,
    "audio": 10,
    "markdown": 11,
    "link": 12,
    "interactive_fiction": 13,
}

# Gallery cell background colors for each category: (light mode, dark mode).
# Each color is six hex digits without the "#".
# To apply a change, run: python manage.py refresh_filetypes
FILETYPE_COLORS = {
    "movie": ("CCCCCC", "2E2E2E"),
    "audio": ("CCCCCC", "2E2E2E"),
    "archive": ("B2DECE", "004A38"),
    "html": ("FEF7DF", "443600"),
    "image": ("FAEBF4", "4A253E"),
    "text": ("FAEBF4", "4A253E"),
    "markdown": ("FAEBF4", "4A253E"),
    "pdf": ("FDEDB1", "544500"),
    "epub": ("FDEDB1", "544500"),
    "link": ("FDEDB1", "544500"),
    "interactive_fiction": ("FDEDB1", "544500"),
    "dir": ("DAEFF5", "003D4B"),
    "unknown": ("FFFFFF", "2E2E2E"),
}

# Colors for single extensions, used in place of the category's colors.
# Example: {".gif": ("E0F0FF", "1F3A52")}
FILETYPE_COLOR_OVERRIDES: dict[str, tuple[str, str]] = {}

# Filenames to skip during directory scanning (case-insensitive comparison)
# These are OS metadata files or other non-gallery content
FILES_TO_IGNORE = [
    ".",
    "..",
    "thumbs.db",
    "downloaded_site.webloc",
    "update_capture.command",
    ".ds_store",
    "icon?",
]

# File extensions to skip during directory scanning (case-insensitive comparison)
# These are auxiliary files that should not appear in the gallery
EXTENSIONS_TO_IGNORE = [
    ".pdf_png_preview",
    ".log",
    ".webloc",
    ".command",
    ".sh",
    ".swf",
]

# When True, files and directories starting with "." are hidden from gallery views
IGNORE_DOT_FILES = True

# Interactive Fiction
# Per-user cap on named save slots per story (each slot is an explicit,
# player-controlled snapshot — see interactive_fiction/models.py SaveState).
MAX_SAVE_SLOTS_PER_STORY = 5
# Upper bound on an imported save-file upload (a JSON envelope containing
# one SaveState.state), checked before attempting json.loads.
MAX_SAVE_FILE_UPLOAD_BYTES = 2_000_000
# Upper bound on an uploaded compiled Ink story (.ink.json) — larger than
# MAX_SAVE_FILE_UPLOAD_BYTES since a full story's compiled content tree is
# typically much bigger than one player's save-state snapshot.
MAX_STORY_UPLOAD_BYTES = 20_000_000
# Compiled Ink JSON "inkVersion" values this interpreter is validated
# against — reject anything else at upload time rather than accepting a
# story the engine was never checked against: the interpreter was built
# and validated exclusively against inkVersion 21 output.
SUPPORTED_INK_VERSIONS = (21,)
# NOTE: no code reads the next three settings.
# Content types a story image upload may declare. image/svg+xml is excluded
# because it can carry scripts.
# STORY_IMAGE_CONTENT_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
# Upper bound on a single story image upload (per-file, and per zip member
# when uploaded bundled with a story, as a zip-bomb guard).
# MAX_STORY_IMAGE_UPLOAD_BYTES = 8_000_000
# Library-grid thumbnail size for a story's cover. build_cover_thumbnail()
# (interactive_fiction/bundle_media.py) uses IMAGE_SIZE.
# STORY_COVER_THUMB_SIZE = {"cover": (300, 300)}
# Cap on CurrentGame.state["transcript"] entries. The transcript
# is presentation history appended to the same JSONB row every turn, so it
# needs a bound to keep that row from growing unboundedly over a very long
# playthrough.
MAX_TRANSCRIPT_TURNS = 200
# Username of the dedicated account that owns every scanner-ingested story
# -- keeps scanned content administratively separate from any
# person's account. Must be created as a one-time deploy step; ingestion
# fails loudly (logged, story skipped) if this account doesn't exist,
# rather than guessing an owner.
IF_SCAN_DEFAULT_OWNER = "if_librarian"
# Stories per library page — mirrors GALLERY_ITEMS_PER_PAGE's role for the
# main gallery, so the library sidebar's pagination behaves the same way
# once the number of stories exceeds one page.
IF_LIBRARY_ITEMS_PER_PAGE = 30
