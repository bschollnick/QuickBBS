"""Scanner ingestion for game bundles under Albums/interactive_fiction/.

Two entry points the scan command calls as an additive post-pass after its
own normal work — the only touch to existing scan code is two call sites in
quickbbs/management/commands/scan.py, not a change to update_database_from_disk
itself:

- ingest_stories(): after an --add_files scan that covers
  Albums/interactive_fiction/, create or refresh a Story for every game
  bundle in it.
- verify_stories(): after --verify_files, tombstone Story rows whose source
  file is gone, and re-validate/refresh rows whose source file changed
  (sha256 drift) or reappeared after being tombstoned.

**A game enters the database as a bundle**: one `.zip` under
`Albums/interactive_fiction/`, carrying its own `manifest.yaml`
(GAME_TITLE, GAME_AUTHOR, REQUIRED_PLUGINS, MAIN_STORY_FILE) and
everything the manifest declares. One bundle maps onto exactly one Story
row, built from the compiled story MAIN_STORY_FILE names. A bundle that
fails its integrity check, or whose MAIN_STORY_FILE names a file it does
not contain, is a real, explicit ingestion failure for that one bundle
(Story.game_ingestion_error set, surfaced in Django admin) — never a
silent skip or a guessed fallback.

**A game folder is never ingested.** Only the bundle beside it is.

REQUIRED_PLUGINS is copied onto the Story row verbatim from the manifest
(plain strings, read via `ink_engine.game_folder.read_manifest()` like
every other manifest field). Only for a story already marked
`Story.is_engine_trusted` does ingestion resolve them against
`discover_api_descriptors()` (which loads the game's own `.py` files), and
a story calling an EXTERNAL that only an undeclared plugin provides is
then left unavailable with the reason in `game_ingestion_error`. An
untrusted story is never checked, since checking would execute its code.

Every bundle's story goes through `validate_story_upload` (from
interactive_fiction.story_creation): a file that isn't compiled Ink is
rejected and logged, never stored as a story. A bundle's EXTERNALs need
no Ink fallback, since its plugins bind them.
"""

from __future__ import annotations

import logging
import zipfile
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from ink_engine.binding import ManifestMismatchError, check_required_plugins
from ink_engine.bundle_integrity import (
    recorded_hashes,
    unrecognized_bundle_version,
    verify_bundle,
)
from ink_engine.engine import load_story_root
from ink_engine.game_folder import (
    GameFolderError,
    check_manifest_supported,
    read_manifest,
)
from ink_engine.game_source import GameSource, GameSourceError, open_game_source

from interactive_fiction.bundle_media import build_cover_thumbnail
from interactive_fiction.engine_api import canonical_game_path, discover_api_descriptors
from interactive_fiction.images import find_file_by_path
from interactive_fiction.models import Story
from interactive_fiction.story_creation import (
    create_story_from_compiled_json,
    unique_story_slug,
    validate_story_upload,
)
from quickbbs.models import DirectoryIndex, FileIndex
from thumbnails.models import ThumbnailFiles

logger = logging.getLogger(__name__)


class _GameManifestError(Exception):
    """A real, explicit game-folder ingestion failure — the message is
    stored verbatim in Story.game_ingestion_error and logged, never
    silently swallowed."""


def _load_game_manifest(game: GameSource | Path) -> dict[str, Any]:
    """Read one game's `manifest.yaml`.

    A thin wrapper over `ink_engine.game_folder.read_manifest()`, which
    owns the parse and its mtime-keyed cache. This function's own job is
    QuickBBS ingestion policy: turning "this game has no readable
    manifest" into `_GameManifestError`, whose message is stored verbatim
    in `Story.game_ingestion_error`.

    Args:
        game: The game's open source, or its folder or bundle path.

    Returns:
        The manifest as a dict. Absent fields are simply absent keys.

    Raises:
        _GameManifestError: The game has no readable manifest, or
            declares a manifest version or story format this engine
            cannot play.
    """
    try:
        check_manifest_supported(game)
        return read_manifest(game)
    except GameFolderError as error:
        raise _GameManifestError(f"Game '{game.name}': {error}") from error


def read_manifest_value(game: GameSource | Path, field: str, default: Any = None) -> Any:
    """Read one value from a game's manifest.

    The manifest is the single source of truth for everything about a
    game, so anything a game declares about itself — which play layout it
    wants, what it is called — is read from here rather than copied onto a
    Story column where the two could drift apart.

    Args:
        game: The game's open source, or its folder or bundle path. A
            bundle path is opened and parsed at each call.
        field: The manifest key to read.
        default: What to return when the game has no readable manifest,
            or the manifest does not carry this field.

    Returns:
        The value, or `default`.
    """
    try:
        return _load_game_manifest(game).get(field, default)
    except _GameManifestError:
        return default


def _get_scan_owner():
    """Look up the dedicated scanner-ingestion owner account.

    Args:
        None.

    Returns:
        The User instance named by settings.IF_SCAN_DEFAULT_OWNER, or None
        if that account doesn't exist — callers must fail loudly (log,
        skip) rather than guessing an owner.
    """
    try:
        return get_user_model().objects.get(username=settings.IF_SCAN_DEFAULT_OWNER)
    except get_user_model().DoesNotExist:
        logger.error(
            "IF_SCAN_DEFAULT_OWNER account '%s' does not exist — no .inkj files will be ingested this run.",
            settings.IF_SCAN_DEFAULT_OWNER,
        )
        return None


def find_inkj_file_by_path(full_filepathname: str) -> FileIndex | None:
    """Resolve one .inkj file's full path directly to its live FileIndex row.

    A `.inkj`-filtered wrapper over
    `interactive_fiction.images.find_file_by_path`.

    Args:
        full_filepathname: The full path to look up (e.g. Story.source_fqfn).

    Returns:
        The matching live FileIndex row (filetype .inkj, not ignored, not
        delete_pending), or None if no such row exists (including when the
        containing directory itself has no DirectoryIndex row).
    """
    return find_file_by_path(full_filepathname, additional_filters={"filetype__fileext__iexact": ".inkj"})


def find_game_file_by_path(full_filepathname: str) -> FileIndex | None:
    """Resolve a story's own source file to its gallery row, whatever it is.

    Unlike `find_inkj_file_by_path` this places no extension filter: a
    bundle's source is a `.zip`, and filtering for `.inkj` answers None
    for every bundled game.

    Args:
        full_filepathname: The source file's real, resolved full path.

    Returns:
        The FileIndex row, or None if the file is not tracked.
    """
    return find_file_by_path(full_filepathname)


def _apply_game_manifest_fields(story: Story, manifest: dict[str, Any], *, cover_thumbnail: ThumbnailFiles | None, default_title: str) -> None:
    """Copy a game's manifest fields and cover onto its Story row, writing the columns that differ, and clear any prior ingestion error."""
    values = {
        "title": str(manifest.get("GAME_TITLE") or default_title),
        "game_author": str(manifest.get("GAME_AUTHOR") or ""),
        "game_required_plugins": list(manifest.get("REQUIRED_PLUGINS") or []),
        "game_new_game_fields": list(manifest.get("NEW_GAME_FIELDS") or []),
        "main_story_member": str(manifest["MAIN_STORY_FILE"]),
        "cover_thumbnail": cover_thumbnail,
        "game_ingestion_error": "",
    }
    changed = [field for field, value in values.items() if getattr(story, field) != value]
    if not changed:
        return
    for field in changed:
        setattr(story, field, values[field])
    story.save(update_fields=[*changed, "updated_at"])


def _placeholder_fqfn(bundle_path: Path) -> str:
    """Return the `source_fqfn` of the row that records why a never-ingested bundle was refused.

    It names no real file, and is the same at every scan, so one bundle has
    one such row, and its first successful ingestion takes the row over.
    """
    return str(bundle_path / "__game_folder__")


def _record_game_ingestion_error(owner, bundle_path: Path, error: str) -> None:
    """Log why a bundle was refused, and record it on the bundle's Story row.

    A bundle with no row gets a placeholder (`_placeholder_fqfn()`), so the
    failure shows in Django admin. A bundle with a row is left unavailable:
    its files on disk are no longer the ones that were ingested.
    """
    logger.error("Game bundle ingestion refused: %s", error)
    story = Story.objects.filter(source_fqfn__in=(str(bundle_path), _placeholder_fqfn(bundle_path))).order_by("source_fqfn").first()
    if story is None:
        story = Story.objects.create(
            owner=owner,
            title=bundle_path.name,
            slug=unique_story_slug(bundle_path.name),
            compiled_json={},
            source_fqfn=_placeholder_fqfn(bundle_path),
            is_available=False,
        )
    _set_game_ingestion_error(story, error)


def _set_game_ingestion_error(story: Story, error: str) -> None:
    """Record a real ingestion failure on an existing Story row.

    Args:
        story: The Story row to update (mutated and saved in place).
        error: The human-readable failure reason (stored verbatim).

    Returns:
        None.
    """
    story.game_ingestion_error = error
    story.is_available = False
    story.save(update_fields=["game_ingestion_error", "is_available", "updated_at"])


#: What `check_bundle_integrity()` decided about one bundle.
INTEGRITY_OK = "ok"
INTEGRITY_NEW_VERSION = "new_version"
INTEGRITY_TAMPERED = "tampered"
INTEGRITY_INVALID = "invalid"


def check_bundle_integrity(story: Story, bundle_path: Path) -> tuple[str, str]:
    """Decide whether a bundle is unchanged, a new release, or tampered with.

    A bundle that fails `verify_bundle()` is refused whatever its version:
    its own recorded hashes do not describe its own contents, so a changed
    version string would otherwise launder a corrupt bundle.

    Otherwise the three stored hashes are compared with the bundle's. A
    difference is a new release when `GAME_VERSION` also changed, and
    tampering when it did not -- the same bundle claiming to be the same
    version is not free to have different contents.

    Args:
        story: The row holding what was recorded at the last ingestion. A
            row with no stored hashes has never been ingested as a bundle
            and is treated as a new release, so its hashes get recorded.
        bundle_path: The `.zip` to check.

    Returns:
        `(decision, detail)` -- one of the INTEGRITY_* constants, and a
        human-readable reason (empty when nothing is wrong).
    """
    try:
        problems = verify_bundle(bundle_path)
        hashes = recorded_hashes(bundle_path)
        version = str(read_manifest_value(bundle_path, "GAME_VERSION", "") or "")
    except (GameSourceError, GameFolderError) as error:
        return INTEGRITY_INVALID, str(error)
    except (OSError, zipfile.BadZipFile) as error:
        # verify_bundle() opens the archive itself and lets a corrupt file
        # raise; a scan reads whatever is on disk and must not die on one.
        return INTEGRITY_INVALID, f"cannot read bundle '{bundle_path.name}': {error}"

    # A container version this reader does not know is a warning, not a
    # refusal: the layout has stayed backward-compatible, and refusing a
    # game over it would be a worse answer than ingesting and saying so.
    unknown_version = unrecognized_bundle_version(bundle_path)
    if unknown_version is not None:
        logger.warning(
            "interactive_fiction.ingestion: bundle '%s' declares bundle_version %s, which this reader does not know; "
            "ingesting anyway, but anything the newer format adds is unaccounted for",
            bundle_path.name,
            unknown_version,
        )

    if problems:
        return INTEGRITY_INVALID, "; ".join(problems)

    return _compare_recorded_hashes(story, hashes, version)


def _compare_recorded_hashes(story: Story, hashes: dict[str, str], version: str) -> tuple[str, str]:
    """Compare a verified bundle's hashes and version with what `story` recorded, as `check_bundle_integrity()`."""
    stored = (story.bundle_manifest_sha256, story.bundle_directory_sha256, story.bundle_story_sha256)
    if not any(stored):
        return INTEGRITY_NEW_VERSION, ""
    if stored == (hashes["manifest"], hashes["directory"], hashes["story"]):
        return INTEGRITY_OK, ""
    if version != story.game_version:
        return INTEGRITY_NEW_VERSION, ""
    return INTEGRITY_TAMPERED, (
        f"bundle contents changed but GAME_VERSION is still '{version}' -- "
        f"the game has been modified since it was ingested and will not run until an administrator approves the new contents "
        f"(Django admin, Stories, action 'Approve the new contents of the selected bundles')"
    )


def record_bundle_hashes(story: Story, bundle_path: Path) -> None:
    """Store a bundle's own hashes and version on its Story row.

    Args:
        story: The row to update (mutated and saved in place).
        bundle_path: The bundle whose claims are recorded.
    """
    hashes = recorded_hashes(bundle_path)
    story.bundle_manifest_sha256 = hashes["manifest"]
    story.bundle_directory_sha256 = hashes["directory"]
    story.bundle_story_sha256 = hashes["story"]
    story.game_version = str(read_manifest_value(bundle_path, "GAME_VERSION", "") or "")
    story.save(
        update_fields=[
            "bundle_manifest_sha256",
            "bundle_directory_sha256",
            "bundle_story_sha256",
            "game_version",
            "updated_at",
        ]
    )


def game_bundles() -> list[Path]:
    """Return every `.zip` bundle under Albums/interactive_fiction/.

    A bundle sits either directly in the games root or one level down in
    its own game folder (`<game>/<game>.zip`, which is how the published
    bundles are laid out). Both are found; nothing deeper is, so an
    archive a game merely SHIPS is never mistaken for the game itself.

    Returns:
        Every bundle, sorted by path. Empty if the games root does not
        exist.
    """
    games_root = Path(DirectoryIndex.get_albums_root()) / "interactive_fiction"
    if not games_root.is_dir():
        return []
    bundles = [entry for entry in games_root.iterdir() if entry.is_file() and entry.suffix.lower() == ".zip"]
    for game_dir in (entry for entry in games_root.iterdir() if entry.is_dir()):
        bundles.extend(entry for entry in game_dir.iterdir() if entry.is_file() and entry.suffix.lower() == ".zip")
    return sorted(bundles, key=str)


def _is_disabled_by_hand(story: Story) -> bool:
    """Return whether an administrator made this story unavailable.

    A refused story has an ingestion error, and a story whose file vanished
    has no compiled story; one with neither was switched off in admin.
    """
    return not story.is_available and not story.game_ingestion_error and bool(story.compiled_json)


#: Manifest fields stored in a column of limited length, and that column.
_LIMITED_MANIFEST_FIELDS = {
    "GAME_TITLE": "title",
    "GAME_AUTHOR": "game_author",
    "GAME_VERSION": "game_version",
    "MAIN_STORY_FILE": "main_story_member",
}


def _check_manifest_lengths(manifest: dict[str, Any]) -> None:
    """Raise `_GameManifestError` when a manifest value does not fit its column."""
    for field, column in _LIMITED_MANIFEST_FIELDS.items():
        limit = getattr(Story._meta.get_field(column), "max_length", None)
        if limit is not None and len(str(manifest.get(field) or "")) > limit:
            raise _GameManifestError(f"{field} is longer than {limit} characters")


def _read_bundle(bundle_path: Path, *, with_story: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a bundle's manifest and its validated compiled story, which is empty without `with_story`.

    Raises:
        _GameManifestError: The manifest cannot be used, or the story it
            names is missing or is not compiled Ink.
        GameSourceError: The bundle cannot be read.
    """
    source = open_game_source(bundle_path)
    try:
        manifest = _load_game_manifest(source)
        _check_manifest_lengths(manifest)
        main_story_file = manifest.get("MAIN_STORY_FILE")
        if not main_story_file or not source.exists(main_story_file):
            raise _GameManifestError(f"MAIN_STORY_FILE '{main_story_file}' is not in the bundle")
        if not with_story:
            return manifest, {}
        data, errors = validate_story_upload(source.read_bytes(main_story_file), require_fallbacks=False)
    finally:
        source.close()
    if data is None:
        raise _GameManifestError(f"MAIN_STORY_FILE is not valid compiled Ink JSON: {'; '.join(errors)}")
    return manifest, data


def _ingest_one_bundle(owner, bundle_path: Path, *, accept_changes: bool = False) -> bool:
    """Create or refresh the one Story for one `.zip` bundle.

    Integrity is decided first and governs everything after it. A bundle
    that fails verification, or that changed without saying so, is left
    unavailable with the reason on the row. A bundle whose contents are new
    loses its `is_engine_trusted` flag: that approval was for other code.
    A playable story whose bundle is unchanged keeps its stored compiled
    story; its manifest fields and cover are still checked.

    Args:
        owner: The scanner-ingestion owner account.
        bundle_path: The bundle's real filesystem path.
        accept_changes: Ingest a bundle that changed under the same
            `GAME_VERSION`, because an administrator approved it.

    Returns:
        True if the bundle's Story row is up to date; False on any
        failure, in which case a row carries `game_ingestion_error` and
        is unavailable, and for a story an administrator disabled, which
        is left as it is.
    """
    bundle_path = canonical_game_path(bundle_path)
    existing = Story.objects.defer("compiled_json").filter(source_fqfn=str(bundle_path)).first()
    if existing is not None and _is_disabled_by_hand(existing):
        return False

    decision, detail = check_bundle_integrity(existing or Story(), bundle_path)
    if decision == INTEGRITY_INVALID or (decision == INTEGRITY_TAMPERED and not accept_changes):
        _record_game_ingestion_error(owner, bundle_path, f"Game bundle '{bundle_path.name}': {detail}")
        return False
    unchanged = existing if existing is not None and existing.is_available and decision == INTEGRITY_OK else None
    try:
        manifest, data = _read_bundle(bundle_path, with_story=unchanged is None)
    except (_GameManifestError, GameSourceError) as error:
        _record_game_ingestion_error(owner, bundle_path, f"Game bundle '{bundle_path.name}': {error}")
        return False
    cover_thumbnail = build_cover_thumbnail(bundle_path)

    placeholders = Story.objects.filter(source_fqfn=_placeholder_fqfn(bundle_path))
    if unchanged is not None:
        with transaction.atomic():
            _apply_game_manifest_fields(unchanged, manifest, cover_thumbnail=cover_thumbnail, default_title=bundle_path.stem)
            placeholders.delete()
        return _passes_manifest_plugin_check(unchanged, bundle_path)

    title = str(manifest.get("GAME_TITLE") or bundle_path.stem)
    with transaction.atomic():
        story = existing or placeholders.first()
        if story is None:
            story = create_story_from_compiled_json(owner, title, data, source_fqfn=str(bundle_path), source_sha256="")
        else:
            if story.is_engine_trusted and decision != INTEGRITY_OK:
                logger.warning(
                    "interactive_fiction.ingestion: '%s' has new contents; an administrator must approve its code again",
                    bundle_path.name,
                )
                story.is_engine_trusted = False
            story.title = title
            story.compiled_json = data
            story.ink_version = str(data.get("inkVersion", ""))
            story.source_fqfn = str(bundle_path)
            story.is_available = True
            story.save(update_fields=["title", "compiled_json", "ink_version", "source_fqfn", "is_available", "is_engine_trusted", "updated_at"])

        _apply_game_manifest_fields(story, manifest, cover_thumbnail=cover_thumbnail, default_title=bundle_path.stem)
        record_bundle_hashes(story, bundle_path)
        # A placeholder left from a failure recorded beside this row; nobody can have played it.
        placeholders.exclude(pk=story.pk).delete()
    return _passes_manifest_plugin_check(story, bundle_path)


def approve_changed_bundle(story: Story) -> str:
    """Accept the bundle now on disk for a story refused because its contents changed.

    The bundle must still match the hashes recorded inside it. The story's
    permission to run code is not restored: `is_engine_trusted` is a
    separate decision about the new contents.

    Args:
        story: The refused story.

    Returns:
        Why the bundle still cannot be used, or "" when the story is
        available again.
    """
    bundle_path = story.bundle_path
    if bundle_path is None:
        return f"'{story}' is not played from a bundle"
    if _ingest_one_bundle(story.owner, bundle_path, accept_changes=True):
        return ""
    story.refresh_from_db(fields=["game_ingestion_error"])
    return story.game_ingestion_error or f"'{story}' was made unavailable by an administrator; make it available first"


def _passes_manifest_plugin_check(story: Story, bundle_path: Path) -> bool:
    """Return whether `story` passes `manifest_plugin_mismatch()`, recording the failure if not."""
    mismatch = manifest_plugin_mismatch(story)
    if not mismatch:
        return True
    error = f"Game bundle '{bundle_path.name}': {mismatch}"
    logger.error("Game bundle ingestion failed: %s", error)
    _set_game_ingestion_error(story, error)
    return False


def manifest_plugin_mismatch(story: Story) -> str:
    """Return why a trusted story's manifest omits a plugin it would use.

    Checks the story's EXTERNAL calls against every discovered plugin: one
    only an undeclared plugin provides means the manifest is incomplete.
    An untrusted story binds nothing, so it is not checked.

    Args:
        story: An ingested story, with its manifest fields applied.

    Returns:
        The mismatch, or "" when there is none or the story is untrusted.
    """
    if not story.is_engine_trusted:
        return ""
    names = story.opted_in_plugin_names()
    try:
        check_required_plugins(discover_api_descriptors(), names, names, root=load_story_root(story.compiled_json))
    except ManifestMismatchError as mismatch:
        return str(mismatch)
    return ""


def ingest_stories() -> int:
    """Create or refresh a Story for every game bundle under
    Albums/interactive_fiction/.

    A bundle is the only thing ingested. A game folder beside its bundle
    would otherwise be ingested a second time, producing two Story rows
    for one game -- one playing the bundle, one playing the folder's
    loose files, each with its own saves.

    Args:
        None.

    Returns:
        The number of bundles whose Story row is up to date after this
        pass, whether or not the row had to change. A bundle that failed (see
        _ingest_one_bundle) is not counted here, but is still recorded —
        via a Story row with game_ingestion_error set — so it remains
        visible in admin.
    """
    owner = _get_scan_owner()
    if owner is None:
        return 0

    ingested = 0
    # Every bundle is re-examined on every pass, not only new ones: a
    # bundle that changed underneath an ingested row is exactly what the
    # integrity check exists to catch.
    for bundle_path in game_bundles():
        if _ingest_one_bundle(owner, bundle_path):
            ingested += 1

    return ingested


def _tombstone(story: Story) -> None:
    """Mark a story unavailable and clear its compiled_json (a tombstone).

    Args:
        story: The scanner-ingested story whose source file is gone.

    Returns:
        None.
    """
    story.is_available = False
    story.compiled_json = {}
    story.save(update_fields=["is_available", "compiled_json", "updated_at"])


def _refresh_from_disk(story: Story, file_entry: FileIndex) -> bool:
    """Re-validate and reload a story's compiled_json from its current source file.

    Args:
        story: The scanner-ingested story to refresh (mutated in place on
            success).
        file_entry: The current FileIndex row for story.source_fqfn.

    Returns:
        True if the refresh applied (and was saved); False if the file
        couldn't be read or failed validation, in which case story is left
        untouched — a half-written file mid-copy must not take down a
        working story, and a real validation failure is logged rather than
        silently discarding the existing content.
    """
    try:
        with open(story.source_fqfn, "rb") as story_file:
            raw_bytes = story_file.read()
    except OSError as exc:
        logger.warning("Could not re-read story file '%s': %s", story.source_fqfn, exc)
        return False

    data, errors = validate_story_upload(raw_bytes)
    if data is None:
        logger.warning("Re-validation failed for '%s', keeping existing content: %s", story.source_fqfn, "; ".join(errors))
        return False

    story.compiled_json = data
    story.ink_version = str(data.get("inkVersion", ""))
    story.source_sha256 = file_entry.file_sha256 or ""
    story.is_available = True
    story.save(update_fields=["compiled_json", "ink_version", "source_sha256", "is_available", "updated_at"])
    return True


def verify_stories() -> tuple[int, int, int]:
    """Tombstone stories whose source file is gone; refresh ones that changed or reappeared.

    Args:
        None.

    Returns:
        (tombstoned_count, restored_count, refreshed_count) — restored_count
        is stories whose source file reappeared at the same path (matched
        by source_fqfn) and had compiled_json refilled on the same row, so
        every player's SaveState/CurrentGame reconnects without FK churn
        (both FKs point at the same, unchanged, Story.pk).
    """
    tombstoned = restored = refreshed = 0

    for story in Story.objects.exclude(source_fqfn="").defer("compiled_json"):
        # A bundle is one self-contained file, verified by its own hashes
        # at ingestion; it has no per-file gallery row to look up, and
        # asking for one answers None and tombstones a live game.
        if story.bundle_path is not None:
            if not story.bundle_path.is_file() and story.is_available:
                _tombstone(story)
                tombstoned += 1
            continue

        if _is_disabled_by_hand(story):
            continue

        file_entry = find_inkj_file_by_path(story.source_fqfn)
        if file_entry is None:
            if story.is_available:
                _tombstone(story)
                tombstoned += 1
            continue

        was_tombstoned = not story.is_available
        sha_changed = bool(file_entry.file_sha256) and file_entry.file_sha256 != story.source_sha256
        if not (was_tombstoned or sha_changed):
            continue

        if _refresh_from_disk(story, file_entry):
            if was_tombstoned:
                restored += 1
            else:
                refreshed += 1

    return tombstoned, restored, refreshed
