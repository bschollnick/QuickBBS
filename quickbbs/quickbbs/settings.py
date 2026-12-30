"""Django settings for the quickbbs project.

Site-specific constants (paths, feature toggles, per-deployment values) live in
quickbbs_settings.py and are re-exported here by a star import, which skips
names with a leading underscore; secrets
(credentials, keys, allowed hosts) live in secrets.py and are imported explicitly.
"""

import contextlib
import logging
import logging.handlers
import os
import socket
from datetime import timedelta
from pathlib import Path
from typing import Any

import humanize
from dbtasks import Periodic
from django_htmx.jinja import django_htmx_script, htmx_script

from quickbbs import __version__ as QUICKBBS_VERSION

# The import is the re-export: Django reads settings off this module, so
# every constant in quickbbs_settings.py has to be a name here.
# Remove the disable if the two settings modules are ever merged.
from quickbbs.quickbbs_settings import *  # pylint: disable=wildcard-import,unused-wildcard-import

#
#   Debug, enables the debugging mode
#
DEBUG = False
# DEBUG = True
print(f"* Debug Mode is {DEBUG}")

#   Django Debug Toolbar, is controlled separately from the debug mode,
#   so that timings can be w/o debug mode performance penalty.
DEBUG_TOOLBAR = False
print(f"* Debug-toolbar is {DEBUG_TOOLBAR}")


class SafeTimedRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """TimedRotatingFileHandler for a log file that several processes rotate."""

    def doRollover(self) -> None:
        """Rotate the log file, then log to a newly opened `baseFilename`.

        Another process may already have renamed or removed the file. The
        stream is closed first because the standard library returns early,
        keeping the stream open on the renamed file, when the dated file
        exists (logging/handlers.py, TimedRotatingFileHandler.doRollover).
        """
        if self.stream:
            self.stream.close()
            self.stream = None
        # Another process may rename the file first.
        with contextlib.suppress(FileNotFoundError):
            super().doRollover()
        if self.stream is None:
            self.stream = self._open()


class SuppressCancelledErrorFilter(logging.Filter):
    """
    Logging filter to suppress CancelledError exceptions from asgiref.

    CancelledError is raised when clients disconnect during async operations
    (e.g., user navigates away before page finishes loading). This is expected
    behavior and should not be logged as an error.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """
        Filter out CancelledError exceptions from asgiref.

        Args:
            record: Log record to filter
        Returns:
            False if record should be suppressed, True otherwise
        """
        # Check if this is a CancelledError exception
        if record.exc_info:
            exc_type = record.exc_info[0]
            # From asgiref (expected) rather than application code
            # (unexpected).
            if exc_type and exc_type.__name__ == "CancelledError" and (record.name.startswith("asyncio") or "asgiref" in record.pathname):
                return False

        # Check if message contains the specific asgiref error
        return "CancelledError exception in shielded future" not in record.getMessage()


logger = logging.getLogger(__name__)


# PIL/Pillow configuration — deferred to avoid loading PIL at settings time.
# Applied on first import of PIL anywhere in the application.
_pil_configured = False


def configure_pil() -> None:
    """Apply PIL/Pillow configuration settings (called once on first PIL usage)."""
    global _pil_configured
    if not _pil_configured:
        from PIL import Image, ImageFile

        Image.MAX_IMAGE_PIXELS = PIL_MAX_IMAGE_PIXELS
        ImageFile.LOAD_TRUNCATED_IMAGES = PIL_LOAD_TRUNCATED_IMAGES
        _pil_configured = True


SECURE_SSL_REDIRECT = True

# ALBUMS_PATH is imported from quickbbs_settings.py by the star import above.
AUTORELOAD_IGNORE_PATHS = [
    os.path.join(ALBUMS_PATH, "Albums"),
]
# Add other paths as needed

# Import secrets from secrets.py (NEVER commit secrets.py to version control)
# Note: ALLOWED_HOSTS, INTERNAL_IPS, SECRET_KEY become module-level names that
# Django reads directly as settings attributes — the import IS the assignment.
try:
    from quickbbs.secrets import (  # pylint: disable=unused-import
        ALLOWED_HOSTS,
        DATABASE_HOST,
        DATABASE_NAME,
        DATABASE_PASSWORD,
        DATABASE_PORT,
        DATABASE_USER,
        INTERNAL_IPS,
        SECRET_KEY,
    )
except ImportError as e:
    raise ImportError("secrets.py not found. Copy secrets.py.example to secrets.py and configure with your credentials.") from e

# ALLOWED_HOSTS is imported from secrets.py

# INTERNAL_IPS is imported from secrets.py

machine_name = socket.gethostname().lower()
print(f"* Running on {machine_name}")

BASE_DIR = Path(__file__).resolve().parent.parent

# Before using the database cache, you must create the cache table with this command:
# python manage.py createcachetable django_session_cache
CACHES: dict[str, dict[str, Any]] = {
    "sessions": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_session_cache",
    },
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "quickbbs-default-cache",
        "TIMEOUT": 90,  # 1.5 minutes
        "OPTIONS": {
            "MAX_ENTRIES": 30000,
            "CULL_FREQUENCY": 3,
        },
    },
    "queue": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "quickbbs-queue-cache",
        "TIMEOUT": 150,  # ~2.5 minutes
        "OPTIONS": {
            "MAX_ENTRIES": 15000,
            "CULL_FREQUENCY": 3,
        },
    },
}

TEMPLATE_PATH = BASE_DIR / "templates"

MEDIA_ROOT = BASE_DIR.resolve().parent

# SECRET_KEY is imported from secrets.py
# SECURITY WARNING: keep the secret key used in production secret!
# Generate a new key with: python -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())'


# Application definition
INSTALLED_APPS = [
    "grappelli",
    "quickbbs.apps.QuickbbsAdminConfig",  # django.contrib.admin with QuickbbsAdminSite
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.postgres",  # GinIndex/TrigramExtension for search trigram indexes
    "django.contrib.sites",
    "django_jinja",
]

if DEBUG_TOOLBAR:
    INSTALLED_APPS += ("debug_toolbar",)

INSTALLED_APPS += [
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.mfa",
    "django.contrib.humanize",
    "cache_watcher",
    "dbbackup",
    "django_icons",
    "django_jinja.contrib._humanize",
    "django_extensions",
    "filetypes",
    "frontend",
    "interactive_fiction",
    "quickbbs",
    "thumbnails",
    "user_preferences",
    "django_htmx",
    "dbtasks",
    "dbtasks.contrib.serve",
]

SITE_ID = 1

# django-extensions reads this when `runserver_plus` is given no address.
RUNSERVERPLUS_SERVER_ADDRESS_PORT = f"{SERVER_IP}:{SERVER_PORT}"

SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
SESSION_CACHE_ALIAS = "sessions"

MIDDLEWARE = [
    "allauth.account.middleware.AccountMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # PERFORMANCE: Download optimization middleware DISABLED - caused P95/P99 regression
    # Increased P95 latency by 2x and P99 by ~200ms under concurrent load
    # The middleware stack overhead is less than the bypass overhead under load
    # "quickbbs.middleware.DownloadOptimizationMiddleware",
    "filetypes.middleware.FiletypeLoaderMiddleware",  # Load filetypes once per worker
    "django.middleware.cache.UpdateCacheMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    # Async-safe wrapper: skips async streaming responses (file downloads),
    # which the upstream stream compressors cannot iterate. See quickbbs/middleware.py.
    "quickbbs.middleware.AsyncSafeCompressionMiddleware",
    "django.middleware.http.ConditionalGetMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.cache.FetchFromCacheMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "debug_toolbar.middleware.DebugToolbarMiddleware",
]

#    'compression_middleware.middleware.CompressionMiddleware',
# Revisit the django-compression-middleware later, it works, but there is a
# perceivable slowdown on the other end (at least wireless/ipad connection on 5ghz).

if DEBUG:
    MIDDLEWARE.remove("django.middleware.cache.FetchFromCacheMiddleware")
    MIDDLEWARE.remove("django.middleware.cache.UpdateCacheMiddleware")

if not DEBUG_TOOLBAR:
    MIDDLEWARE.remove("debug_toolbar.middleware.DebugToolbarMiddleware")

# Security Settings
X_FRAME_OPTIONS = "DENY"

# HTTPS Security Settings
SECURE_HSTS_SECONDS = 31536000  # 1 year
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_BROWSER_XSS_FILTER = True
SECURE_REFERRER_POLICY = "same-origin"

ROOT_URLCONF = "quickbbs.urls"

# ASGI Application (for async support with uvicorn/hypercorn)
ASGI_APPLICATION = "quickbbs.asgi.application"

TEMPLATES = [
    {
        "NAME": "Django",
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            TEMPLATE_PATH,
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "quickbbs.context_processors.site_branding",
            ],
        },
    },
    {
        "NAME": "Jinja2",
        "BACKEND": "django_jinja.backend.Jinja2",
        "APP_DIRS": True,
        "DIRS": [
            TEMPLATE_PATH,
        ],
        "OPTIONS": {
            # Match the template names ending in .html but not the ones in the admin folder.
            "match_extension": ".jinja",
            "extensions": [
                "jinja2.ext.do",
                "jinja2.ext.loopcontrols",
                "jinja2.ext.i18n",
                "django_jinja.builtins.extensions.CsrfExtension",
                "django_jinja.builtins.extensions.CacheExtension",
                "django_jinja.builtins.extensions.TimezoneExtension",
                "django_jinja.builtins.extensions.UrlsExtension",
                "django_jinja.builtins.extensions.StaticFilesExtension",
                "django_jinja.builtins.extensions.DjangoFiltersExtension",
            ],
            "globals": {
                "icon": "django_icons.templatetags.icons.icon_tag",
                "static": "django.templatetags.static.static",
                "url": "django.urls.reverse",
                "htmx_script": htmx_script,
                "django_htmx_script": django_htmx_script,
                "any": any,
                "all": all,
                "naturaldelta": humanize.naturaldelta,
                "precisedelta": humanize.precisedelta,
                "naturalsize": humanize.naturalsize,
            },
            "filters": {
                # Renders the inline emphasis tags story text is allowed to
                # use (<i>/<b>) while keeping everything else escaped. Story
                # text is untrusted Albums-tree content, so it must never be
                # passed through |safe -- see interactive_fiction.story_markup.
                "story_html": "interactive_fiction.story_markup.story_html",
            },
            "constants": {
                "app_version": QUICKBBS_VERSION,
                "site_header_image_settings": SITE_HEADER_IMAGE_SETTINGS,
            },
            "bytecode_cache": {
                "name": "default",
                "backend": "django_jinja.cache.BytecodeCache",
                "enabled": not DEBUG,  # needs to be negated, since TRUE for debug should be enabled - False
            },
            "autoescape": True,
            "auto_reload": True,
            "translation_engine": "django.utils.translation",
        },
    },
]

WSGI_APPLICATION = "quickbbs.wsgi.application"

# Database configuration - credentials imported from secrets.py
# https://docs.djangoproject.com/en/1.9/ref/settings/#databases
#
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST, PORT are imported from secrets.py
        "NAME": DATABASE_NAME,
        "USER": DATABASE_USER,
        "PASSWORD": DATABASE_PASSWORD,
        "HOST": DATABASE_HOST,
        "PORT": DATABASE_PORT,
        "CONN_MAX_AGE": 0,  # Let psycopg pool manage connection lifetime
        "OPTIONS": {
            "pool": {
                "min_size": 5,  # Keep minimum connections ready
                "max_size": 50,  # Limit to 50 connections (matches user concurrency)
                "max_lifetime": 60,  # Connection max lifetime (60 seconds)
                "max_idle": 5,  # Max idle time before closing (5 seconds)
                "timeout": 15,  # Connection timeout (seconds)
            },
        },
        "TEST": {
            "NAME": "test_quickbbs",  # Explicit name — avoids implicit test_postgres
            "OPTIONS": {},  # No pool — test runner needs direct autocommit connections
        },
    },
}

# Seeds filetypes into each new test database, the way refresh_filetypes
# seeds a new real one.
TEST_RUNNER = "quickbbs.test_runner.QuickBBSTestRunner"

AUTHENTICATION_BACKENDS = (
    # Needed to login by username in Django admin, regardless of `allauth`
    "django.contrib.auth.backends.ModelBackend",
    # `allauth` specific authentication methods, such as login by e-mail
    "allauth.account.auth_backends.AuthenticationBackend",
)

# Password validation
# https://docs.djangoproject.com/en/1.9/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/New_York"
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/1.9/howto/static-files/

STATIC_URL = "/static/"

STATIC_ROOT = os.path.join(BASE_DIR, "static")

# RESOURCES_PATH must NOT be listed here: resources/ is served directly by
# frontend.serve_up.static_or_resources() and is the single source of truth
# for custom assets. Listing it made `collectstatic` copy the entire
# resources/ tree into static/, creating stale shadow copies -- see
# .claude/templates-frontend.md "Serving Priority".
# collectstatic now only collects app assets (admin, grappelli, etc.).
STATICFILES_DIRS: list[str] = []

# Using default StaticFilesStorage (ManifestStaticFilesStorage caused manifest issues)

ACCOUNT_AUTHENTICATED_LOGIN_REDIRECTS = True
ACCOUNT_SIGNUP_ENABLED = REGISTRATION_OPEN
ACCOUNT_LOGOUT_REDIRECT_URL = "/albums"
ACCOUNT_SESSION_REMEMBER = True  # Always persist sessions; don't rely on "Remember me" checkbox
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/albums"

# --- MFA / Passkey Configuration ---
MFA_SUPPORTED_TYPES = ["webauthn", "recovery_codes"]
MFA_PASSKEY_LOGIN_ENABLED = True
MFA_PASSKEY_SIGNUP_ENABLED = False
MFA_RECOVERY_CODE_COUNT = 10
MFA_RECOVERY_CODE_DIGITS = 8

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# django-dbtasks — database-backed task backend (thread-based workers, no fork)
# Start worker with: python manage.py taskrunner
TASKS = {
    "default": {
        "BACKEND": "dbtasks.backend.DatabaseBackend",
        "OPTIONS": {
            "retain": timedelta(days=TASK_RETAIN_DAYS),
            "periodic": {
                "quickbbs.tasks.daily_cleanup_finished_jobs": Periodic("0 0 * * *"),
                "quickbbs.tasks.weekly_vacuum_check": Periodic("0 6 * * 0"),
                "quickbbs.tasks.check_ssl_cert_expiry": Periodic("0 6 * * *"),
            },
        },
    },
}

# SSL certificate file to monitor for upcoming expiration (see
# quickbbs.tasks.check_ssl_cert_expiry). All start_*.sh scripts point at the
# same certs/ directory, so a single path covers every server variant.
# Set to None to disable the expiration check entirely.
SSL_CERT_PATH = os.path.join(BASE_DIR, "..", "certs", "quickbbs_cert.pem")
SSL_CERT_WARN_DAYS = 30

# Settings for django-icons
DJANGO_ICONS = {
    "DEFAULTS": {
        "renderer": "fontawesome4",
    },
}


def show_toolbar(request) -> bool:
    """Return True when the debug toolbar should render (DEBUG_TOOLBAR enabled).

    Used as SHOW_TOOLBAR_CALLBACK so the toolbar ignores INTERNAL_IPS and
    follows the DEBUG_TOOLBAR setting alone. The request argument is required
    by the callback signature but unused.
    """
    return DEBUG_TOOLBAR is True


if DEBUG_TOOLBAR:
    DEBUG_TOOLBAR_CONFIG = {
        # Toolbar options
        "RESULTS_CACHE_SIZE": 100,
        "SHOW_COLLAPSED": False,
        "SHOW_TOOLBAR_CALLBACK": show_toolbar,
        "SQL_WARNING_THRESHOLD": 100,  # milliseconds
        "SHOW_TEMPLATE_CONTEXT": True,
    }

    DEBUG_TOOLBAR_PANELS = [
        "debug_toolbar.panels.history.HistoryPanel",  # Here it is
        "debug_toolbar.panels.versions.VersionsPanel",
        "debug_toolbar.panels.timer.TimerPanel",
        "debug_toolbar.panels.settings.SettingsPanel",
        "debug_toolbar.panels.headers.HeadersPanel",
        "debug_toolbar.panels.request.RequestPanel",
        "debug_toolbar.panels.sql.SQLPanel",
        "debug_toolbar.panels.templates.TemplatesPanel",
        "debug_toolbar.panels.staticfiles.StaticFilesPanel",
        "debug_toolbar.panels.cache.CachePanel",
        "debug_toolbar.panels.signals.SignalsPanel",
        "debug_toolbar.panels.logging.LoggingPanel",
        "debug_toolbar.panels.redirects.RedirectsPanel",
    ]

# Django-dbbackup settings
DBBACKUP_DIRECTORY = os.path.join(BASE_DIR.parent, "backups", "database")
# django-dbbackup writes the whole dump to a temporary file before storing it.
# This keeps that file off the startup disk. The directory must already exist.
DBBACKUP_TMP_DIR = DBBACKUP_DIRECTORY
# Defining STORAGES replaces Django's default value, so "default" and
# "staticfiles" repeat the entries from django/conf/global_settings.py.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "dbbackup": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": DBBACKUP_DIRECTORY},
    },
}
DBBACKUP_CLEANUP_KEEP = 5  # Keep 5 most recent backups
DBBACKUP_CLEANUP_KEEP_MEDIA = 30  # Keep 30 most recent media backups
DBBACKUP_FILENAME_TEMPLATE = "quickbbs-{datetime}.{extension}"
DBBACKUP_MEDIA_FILENAME_TEMPLATE = "quickbbs-media-{datetime}.{extension}"

# Optional: Encrypt backups (requires cryptography package)
# DBBACKUP_GPG_RECIPIENT = 'your-gpg-key-id'

_cache_monitor_handlers: list[str] = []
if CACHE_MONITORING:
    _cache_monitor_handlers = ["cache_file"]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "suppress_cancelled": {
            "()": "quickbbs.settings.SuppressCancelledErrorFilter",
        },
    },
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {asctime} {message}",
            "style": "{",
        },
    },
    "handlers": {
        # Web server: general activity (Django, views, cache_watcher, etc.)
        "rotating_file": {
            "level": "INFO",
            "class": "quickbbs.settings.SafeTimedRotatingFileHandler",
            "filename": os.path.join(BASE_DIR, "logs", "quickbbs.log"),
            "when": "midnight",
            "interval": 1,
            "backupCount": 30,
            "formatter": "verbose",
            "encoding": "utf-8",
            "filters": ["suppress_cancelled"],
        },
        # Web server: ERROR and above only, mirrors rotating_file's records
        "error_file": {
            "level": "ERROR",
            "class": "quickbbs.settings.SafeTimedRotatingFileHandler",
            "filename": os.path.join(BASE_DIR, "logs", "error.log"),
            "when": "midnight",
            "interval": 1,
            "backupCount": 30,
            "formatter": "verbose",
            "encoding": "utf-8",
            "filters": ["suppress_cancelled"],
        },
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "simple",
            "filters": ["suppress_cancelled"],
        },
        "cache_file": {
            "level": "DEBUG",
            "class": "quickbbs.settings.SafeTimedRotatingFileHandler",
            "filename": os.path.join(BASE_DIR, "logs", "cache_logging.log"),
            "when": "midnight",
            "interval": 1,
            "backupCount": 3,
            "formatter": "verbose",
            "encoding": "utf-8",
        },
        # Task worker (taskrunner process): dbtasks runner + django.tasks signals
        # + quickbbs.tasks job bodies (thumbnail generation, cleanup, vacuum, etc.)
        "task_worker_file": {
            "level": "DEBUG",
            "class": "quickbbs.settings.SafeTimedRotatingFileHandler",
            "filename": os.path.join(BASE_DIR, "logs", "task_worker.log"),
            "when": "midnight",
            "interval": 1,
            "backupCount": 30,
            "formatter": "verbose",
            "encoding": "utf-8",
        },
        # Task worker: ERROR and above only, mirrors task_worker_file's records
        "task_worker_error_file": {
            "level": "ERROR",
            "class": "quickbbs.settings.SafeTimedRotatingFileHandler",
            "filename": os.path.join(BASE_DIR, "logs", "task_worker-errors.log"),
            "when": "midnight",
            "interval": 1,
            "backupCount": 30,
            "formatter": "verbose",
            "encoding": "utf-8",
        },
    },
    "root": {
        "handlers": ["rotating_file", "error_file", "console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["rotating_file", "error_file", "console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["rotating_file", "error_file", "console"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.security": {
            "handlers": ["rotating_file", "error_file", "console"],
            "level": "WARNING",
            "propagate": False,
        },
        "cache_watcher": {
            "handlers": ["rotating_file", "error_file", *_cache_monitor_handlers],
            "level": "DEBUG",
            "propagate": False,
        },
        # SSL certificate expiry check: runs as a periodic task, but the
        # certificate's health is a web server / deployment concern, so it's
        # kept out of task_worker.log and routed here instead.
        "quickbbs.ssl_cert": {
            "handlers": ["rotating_file", "error_file", "console"],
            "level": "DEBUG",
            "propagate": False,
        },
        # Diagnostic: every Favorite deleted through the ORM, with a captured
        # call stack.
        # See quickbbs/favorite_delete_logging.py.
        "quickbbs.favorite_deletes": {
            "handlers": ["rotating_file", "error_file", "console"],
            "level": "INFO",
            "propagate": False,
        },
        # Task worker (taskrunner process) loggers
        "dbtasks.runner": {
            "handlers": ["task_worker_file", "task_worker_error_file", "console"],
            "level": "DEBUG",
            "propagate": False,
        },
        "django.tasks": {
            "handlers": ["task_worker_file", "task_worker_error_file", "console"],
            "level": "DEBUG",
            "propagate": False,
        },
        "quickbbs.tasks": {
            "handlers": ["task_worker_file", "task_worker_error_file", "console"],
            "level": "DEBUG",
            "propagate": False,
        },
    },
}
