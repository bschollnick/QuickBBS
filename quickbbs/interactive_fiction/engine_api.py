"""QuickBBS's list of plugin sources for `ink_engine.discovery.discover_plugins()`.

`ink_engine` (a separate library, distinct from this Django app's
`interactive_fiction` package) never imports Django and never sees a
`Story` row, so the trust decision is made here. A game folder or bundle
under `Albums/interactive_fiction/` is scanned only when a `Story` marked
`is_engine_trusted` points at it; `ink_engine.discovery.mount_game()`
makes it importable, and its dotted module name is passed to
`discover_plugins()` with the engine's own plugin package.
"""

from __future__ import annotations

import logging
from pathlib import Path

from django.apps import apps
from ink_engine.discovery import (
    ENGINE_PLUGIN_PACKAGE,
    discover_plugins,
    mount_game,
)
from ink_engine.plugin import Plugin

from quickbbs.directoryindex import DirectoryIndex
from quickbbs.MonitoredCache import ThreadSafeLRUCache

logger = logging.getLogger(__name__)

# discover_api_descriptors() runs at least once per turn. Its result changes
# only when a Story is saved (the post_save receiver in signals.py) or
# scan_if_stories runs (sync_engine_apis()), and both clear this cache, so
# it has no expiry time.
_API_DESCRIPTOR_CACHE_KEY = "descriptors"
_api_descriptor_cache: ThreadSafeLRUCache = ThreadSafeLRUCache(maxsize=1)


def clear_api_descriptor_cache() -> None:
    """Drop the cached `discover_api_descriptors()` result.

    Called whenever the underlying facts can have changed: a `Story` is
    saved (its `is_engine_trusted` flag may have flipped) or a scan runs
    (game folders may have been added/removed on disk).
    """
    _api_descriptor_cache.pop(_API_DESCRIPTOR_CACHE_KEY, None)


def _trusted_game_module_names() -> list[str]:
    """Mount every trusted game under Albums and return its dotted module name.

    Returns:
        Module names for `discover_plugins()`, one per game folder or
        bundle whose `Story` row is `is_engine_trusted`. An untrusted game
        is skipped and logged; it stays listed but is never executed.
    """
    # interactive_fiction.models imports this module, so the model comes
    # from the app registry.
    story_model = apps.get_model("interactive_fiction", "Story")

    games_root = Path(DirectoryIndex.get_albums_root()) / "interactive_fiction"
    if not games_root.is_dir():
        return []

    # A bundle sits either in the games root or one level down in its own
    # game folder, which is how the published bundles are laid out.
    candidates = list(games_root.iterdir())
    candidates.extend(
        entry for game_dir in games_root.iterdir() if game_dir.is_dir() for entry in game_dir.iterdir() if entry.suffix.lower() == ".zip"
    )

    trusted_names: list[str] = []
    for game in sorted(candidates, key=str):
        if game.is_dir() and (game / "__init__.py").exists():
            # A folder game's Story points at a file INSIDE it.
            is_trusted = story_model.objects.filter(source_fqfn__startswith=str(game).rstrip("/") + "/", is_engine_trusted=True).exists()
        elif game.is_file() and game.suffix.lower() == ".zip":
            # A bundle's Story points at the bundle itself. Matched
            # exactly: a prefix match would let `<game>.zip.bak` claim
            # `<game>.zip`'s trust.
            is_trusted = story_model.objects.filter(source_fqfn=str(game), is_engine_trusted=True).exists()
        else:
            continue

        if not is_trusted:
            logger.info(
                "interactive_fiction.engine_api: skipping '%s' — no trusted Story marks this game safe to execute (Story.is_engine_trusted)",
                game.name,
            )
            continue

        # The mount is held, not released: the modules it makes importable
        # stay imported for the worker's life.
        package = mount_game(game).package
        # A game can be present as a folder and as a bundle inside it;
        # discover_plugins() rejects a package offered twice.
        if package not in trusted_names:
            trusted_names.append(package)
    return trusted_names


def discover_api_descriptors() -> dict[str, Plugin]:
    """Scan the engine's own generic plugin directory plus every trusted
    game folder, and return their combined `Plugin`s.

    Cached until `clear_api_descriptor_cache()` is called — this is called
    at least once per turn, and the underlying directory scan / trust query
    only changes on a game-folder scan or a `Story` save (trust flag
    toggled in admin), both of which explicitly clear the cache.

    Returns:
        A dict of {plugin_name: Plugin}, spanning the generic plugin
        directory and every currently-trusted game folder.

    Raises:
        ValueError: Two sources declare a `Plugin` with the same name — a
            real, unambiguous configuration error, never silently
            resolved by picking one arbitrarily.
    """
    cached = _api_descriptor_cache.get(_API_DESCRIPTOR_CACHE_KEY)
    if cached is not None:
        return cached

    descriptors = discover_plugins([ENGINE_PLUGIN_PACKAGE, *_trusted_game_module_names()])
    _api_descriptor_cache[_API_DESCRIPTOR_CACHE_KEY] = descriptors
    return descriptors
