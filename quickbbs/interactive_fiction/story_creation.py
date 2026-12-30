"""Validate compiled Ink JSON and create `Story` rows from it, for the upload form and for ingestion."""

from __future__ import annotations

import json
from typing import Any

from django.conf import settings
from django.utils.text import slugify
from ink_engine.engine import (
    InkPathError,
    find_unbound_externals,
    load_story_root,
)

from interactive_fiction.models import Story

#: Slugs that are fixed addresses under `/if/` (`urls.py`), so a story with one could not be opened.
RESERVED_STORY_SLUGS: frozenset[str] = frozenset({"preferences", "upload"})


def title_errors(title: str) -> list[str]:
    """Return what is wrong with a posted story title; an empty list when it can be stored."""
    limit = Story._meta.get_field("title").max_length or 0
    if len(title) > limit:
        return [f"Title is too long (max {limit} characters)."]
    return ["Title contains a character that cannot be stored."] if "\0" in title else []


def validate_story_upload(raw_bytes: bytes, *, require_fallbacks: bool = True) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate an uploaded compiled-Ink-JSON file.

    Args:
        raw_bytes: The raw uploaded file content.
        require_fallbacks: Reject an EXTERNAL with no Ink fallback. A game
            bundle passes False, since its plugins bind its EXTERNALs.

    Returns:
        (parsed_json, errors) — parsed_json is None if validation failed
        (errors is then non-empty); otherwise parsed_json is the decoded
        dict and errors is empty. Checks, in order: parses as JSON; has
        the expected top-level Ink structure (inkVersion/root/listDefs
        keys); inkVersion is in settings.SUPPORTED_INK_VERSIONS; and,
        when `require_fallbacks` is set, every EXTERNAL call resolves to
        a same-named Ink fallback (find_unbound_externals(), naming each
        unbound function in the error).
    """
    try:
        data = json.loads(raw_bytes)
    except (ValueError, UnicodeDecodeError):
        return None, ["File is not valid JSON."]

    if not isinstance(data, dict) or not all(key in data for key in ("inkVersion", "root", "listDefs")):
        return None, ["File does not look like compiled Ink JSON (missing inkVersion/root/listDefs)."]

    if data["inkVersion"] not in settings.SUPPORTED_INK_VERSIONS:
        supported = ", ".join(str(v) for v in settings.SUPPORTED_INK_VERSIONS)
        return None, [f"inkVersion {data['inkVersion']} is not supported (supported: {supported})."]

    try:
        root = load_story_root(data)
    except InkPathError as exc:
        return None, [f"Compiled JSON could not be loaded: {exc}"]

    unbound = find_unbound_externals(root) if require_fallbacks else []
    if unbound:
        names = ", ".join(unbound)
        return None, [f"EXTERNAL function(s) with no ink fallback: {names}."]

    return data, []


def create_story_from_compiled_json(owner, title: str, data: dict[str, Any], *, source_fqfn: str = "", source_sha256: str = "") -> Story:
    """Create a new Story row from already-validated compiled Ink JSON.

    Shared by upload() (source_fqfn/source_sha256 left at their defaults —
    an upload-form story has no scanner-tracked source file) and
    interactive_fiction.ingestion.ingest_stories() (which passes both,
    scanner-ingestion fields).

    Args:
        owner: The story's owner.
        title: The story's title.
        data: Already-validated compiled Ink JSON (see validate_story_upload()).
        source_fqfn: The scanner-tracked source file's full path, or "" for
            an upload-form story.
        source_sha256: The scanner-tracked source file's sha256, or "" for
            an upload-form story.

    Returns:
        The newly created Story, not public by default.
    """
    return Story.objects.create(
        owner=owner,
        title=title,
        slug=unique_story_slug(title),
        compiled_json=data,
        ink_version=str(data.get("inkVersion", "")),
        is_public=False,
        source_fqfn=source_fqfn,
        source_sha256=source_sha256,
    )


def unique_story_slug(title: str) -> str:
    """Generate a unique Story.slug from a title, appending -2/-3/... when it is taken or reserved.

    Args:
        title: The story's title.

    Returns:
        A slug, cut to the column's length, that no existing Story uses
        and that is not one of `RESERVED_STORY_SLUGS`.
    """
    limit = Story._meta.get_field("slug").max_length or 0
    base = slugify(title)[:limit].strip("-") or "story"
    slug = base
    number = 2
    while slug in RESERVED_STORY_SLUGS or Story.objects.filter(slug=slug).exists():
        suffix = f"-{number}"
        slug = f"{base[: limit - len(suffix)]}{suffix}"
        number += 1
    return slug
