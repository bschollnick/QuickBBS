"""QuickBBS's list of plugin sources for `ink_engine.discovery.discover_plugins()`.

`ink_engine` (a separate library, distinct from this Django app's
`interactive_fiction` package) never imports Django and never sees a
`Story` row, so the trust decision is made here. A game folder or bundle
under `Albums/interactive_fiction/` is scanned only when an available
`Story` marked `is_engine_trusted` points at it; `ink_engine.discovery.mount_game()`
makes it importable, and its dotted module name is passed to
`discover_plugins()` with the engine's own plugin package.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from django.apps import apps
from ink_engine.discovery import (
    ENGINE_PLUGIN_PACKAGE,
    discover_plugins,
    mount_game,
)
from ink_engine.plugin import Plugin

from quickbbs.directoryindex import DirectoryIndex
from quickbbs.MonitoredCache import ThreadSafeLRUCache

if TYPE_CHECKING:
    from interactive_fiction.models import Story

logger = logging.getLogger(__name__)

#: One trusted game: its `source_fqfn`, then its bundle's manifest and directory hashes.
_TrustedGame = tuple[str, str, str]

# discover_api_descriptors() runs at least once per turn. The cached value is
# kept with the trusted games it was built from, so a change made by another
# server process or by a scan is seen at the next call.
_API_DESCRIPTOR_CACHE_KEY = "descriptors"
_api_descriptor_cache: ThreadSafeLRUCache = ThreadSafeLRUCache(maxsize=1)

# Mounting a game replaces its entries in sys.modules, so one thread rebuilds at a time.
_discovery_lock = threading.Lock()


def clear_api_descriptor_cache() -> None:
    """Drop this process's cached `discover_api_descriptors()` result.

    Called when a `Story` is saved and when a scan runs.
    """
    _api_descriptor_cache.pop(_API_DESCRIPTOR_CACHE_KEY, None)


def canonical_game_path(path: Path) -> Path:
    """Return `path` in the form every stored `source_fqfn` uses.

    `DirectoryIndex.get_albums_root()` is lowercased, but a name read from
    disk under it keeps its own capitals.

    Args:
        path: A game folder or bundle path, in any case.

    Returns:
        The same path, lowercased.
    """
    return Path(str(path).lower())


def _games_root() -> Path:
    """Return the folder that holds every game, which may not exist."""
    return Path(DirectoryIndex.get_albums_root()) / "interactive_fiction"


def _trusted_games() -> tuple[_TrustedGame, ...]:
    """Return every game whose code may run: its `Story` is trusted and available.

    A game that ingestion refused is unavailable, so its code does not run
    while its `is_engine_trusted` flag is still set.
    """
    if not _games_root().is_dir():
        return ()
    # interactive_fiction.models imports this module, so the model comes
    # from the app registry.
    story_model: type[Story] = apps.get_model("interactive_fiction", "Story")
    rows = story_model.objects.filter(is_engine_trusted=True, is_available=True).exclude(source_fqfn="").order_by("pk")
    return tuple(rows.values_list("source_fqfn", "bundle_manifest_sha256", "bundle_directory_sha256"))


def _trusted_game_module_names(trusted_games: tuple[_TrustedGame, ...]) -> list[str]:
    """Mount every trusted game under Albums and return its dotted module name.

    Args:
        trusted_games: What `_trusted_games()` returned.

    Returns:
        Module names for `discover_plugins()`, one per game folder or
        bundle. An untrusted game is skipped and logged; it stays listed
        but is never executed.
    """
    games_root = _games_root()
    if not games_root.is_dir():
        return []
    sources = {source for source, _manifest_hash, _directory_hash in trusted_games}

    # A bundle sits either in the games root or one level down in its own
    # game folder, which is how the published bundles are laid out.
    candidates = list(games_root.iterdir())
    candidates.extend(
        entry for game_dir in games_root.iterdir() if game_dir.is_dir() for entry in game_dir.iterdir() if entry.suffix.lower() == ".zip"
    )

    trusted_names: list[str] = []
    for game in sorted(candidates, key=str):
        stored_path = str(canonical_game_path(game))
        if game.is_dir() and (game / "__init__.py").exists():
            # A folder game's Story points at a file INSIDE it.
            is_trusted = any(source.startswith(f"{stored_path}/") for source in sources)
        elif game.is_file() and game.suffix.lower() == ".zip":
            # A bundle's Story points at the bundle itself. Matched
            # exactly: a prefix match would let `<game>.zip.bak` claim
            # `<game>.zip`'s trust.
            is_trusted = stored_path in sources
        else:
            continue

        if not is_trusted:
            logger.info(
                "interactive_fiction.engine_api: skipping '%s' — no trusted, available Story marks this game safe to execute",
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
    game, and return their combined `Plugin`s.

    The result is cached until the trusted games change, which one query
    per call checks: a game trusted, refused or updated by another server
    process or by a scan is picked up without a restart.

    Returns:
        A dict of {plugin_name: Plugin}, spanning the generic plugin
        directory and every trusted, available game.

    Raises:
        ValueError: Two sources declare a `Plugin` with the same name.
    """
    trusted_games = _trusted_games()
    with _discovery_lock:
        cached = _api_descriptor_cache.get(_API_DESCRIPTOR_CACHE_KEY)
        if cached is not None and cached[0] == trusted_games:
            return cached[1]
        descriptors = discover_plugins([ENGINE_PLUGIN_PACKAGE, *_trusted_game_module_names(trusted_games)])
        _api_descriptor_cache[_API_DESCRIPTOR_CACHE_KEY] = (trusted_games, descriptors)
        return descriptors
