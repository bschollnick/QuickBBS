"""Story-management views for the interactive_fiction app.

story_image()/story_video()/story_styles() serve files from a story's
bundle, and story_cover() its stored cover thumbnail. upload()/edit() are the
authoring flow, which takes one compiled story file and no media.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.cache import get_conditional_response

from interactive_fiction.bundle_media import (
    is_picture_or_video,
    prose_styles_member,
    resolve_tag_in_bundle,
    serve_member,
)
from interactive_fiction.models import Story
from interactive_fiction.story_access import get_accessible_story
from interactive_fiction.story_creation import (
    create_story_from_compiled_json,
    title_errors,
    validate_story_upload,
)
from quickbbs.common import can_upload_story, require_login_if_configured
from thumbnails.models import ThumbnailFiles


def _story_cache_control(story: Story) -> str:
    """Return the Cache-Control value for a story's media.

    "no-cache" lets a copy be kept but checked, by its ETag, before each
    use, so an updated bundle shows at once. Only the visitor's own browser
    may keep a private story's media, or any when sign-in is required.
    """
    scope = "public" if story.is_public and not settings.QUICKBBS_REQUIRE_LOGIN else "private"
    return f"{scope}, no-cache"


def _serve_tag(request: WSGIRequest, slug: str, tag_name: str, *, ranged: bool) -> HttpResponseBase:
    """Serve the picture or video a media tag names; 404 for any other file, so a game's story and code stay private."""
    story = get_accessible_story(request, slug, defer_compiled=True)
    if isinstance(story, HttpResponse):
        return story
    bundle = story.bundle_path
    if bundle is None:
        return HttpResponse(status=404)
    member = resolve_tag_in_bundle(bundle, tag_name, is_engine_trusted=story.is_engine_trusted)
    if member is None or not is_picture_or_video(member):
        return HttpResponse(status=404)
    return serve_member(request, bundle, member, cache_control=_story_cache_control(story), ranged=ranged)


@require_login_if_configured
def story_image(request: WSGIRequest, slug: str, tag_name: str) -> HttpResponseBase:
    """Serve one image from a story's bundle, by its own media tag.

    Gated by the same user_can_access() check as the story itself (not
    login_required alone) — otherwise a guessable image URL would leak
    private story art to any authenticated user, or to anonymous users for
    a non-public story.

    Args:
        request: The incoming request.
        slug: The story's slug.
        tag_name: The tag as the story wrote it, resolved by the game's
            own rules (`bundle_media.resolve_tag_in_bundle`).

    Returns:
        The image, streamed from inside the bundle, or 404 when the story
        has no bundle, or the tag names no picture or video. 403 if the
        user may not read this story.

    Raises:
        Http404: If no accessible Story matches slug.
    """
    return _serve_tag(request, slug, tag_name, ranged=False)


@require_login_if_configured
def story_video(request: WSGIRequest, slug: str, tag_name: str) -> HttpResponseBase:
    """Serve one video from a story's bundle, with Range-request support.

    Gated the same way as story_image() above. A browser cannot seek
    without Range, so `serve_member` answers 206 for one.

    Args:
        request: The incoming request.
        slug: The story's slug.
        tag_name: The tag as the story wrote it.

    Returns:
        The video, streamed from inside the bundle, or 404 when the story
        has no bundle, or the tag names no picture or video.

    Raises:
        Http404: If no accessible Story matches slug.
    """
    return _serve_tag(request, slug, tag_name, ranged=True)


@require_login_if_configured
def story_styles(request: WSGIRequest, slug: str) -> HttpResponseBase:
    """Serve the game's own stylesheet from its bundle.

    Gated the same way as story_image().

    Args:
        request: The incoming request.
        slug: The story's slug.

    Returns:
        The stylesheet as `text/css`, or 404 when the story has no bundle
        or the game ships no stylesheet.

    Raises:
        Http404: If no accessible Story matches slug.
    """
    story = get_accessible_story(request, slug, defer_compiled=True)
    if isinstance(story, HttpResponse):
        return story

    bundle = story.bundle_path
    member = None if bundle is None else prose_styles_member(bundle)
    if bundle is None or member is None:
        return HttpResponse(status=404)
    return serve_member(request, bundle, member, cache_control=_story_cache_control(story))


@require_login_if_configured
def story_cover(request: WSGIRequest, slug: str) -> HttpResponseBase:
    """Serve a story's library-grid cover thumbnail.

    Served from the thumbnail cached on the row at ingestion, never by
    reading the bundle: a library page is 30 cards, each its own request,
    and opening a bundle costs ~44 ms against ~0 for a stored blob.

    Gated the same way as story_image() and play() (user_can_access(), not
    login_required) so the library page's anonymous public-story branch can
    still render covers.

    Args:
        request: The incoming request.
        slug: The story's slug.

    Returns:
        The cover thumbnail (always JPEG, per ThumbnailFiles' own output
        format), or 404 when the game ships no cover -- a cosmetic gap,
        not an error.

    Raises:
        Http404: If no accessible Story matches slug.
    """
    story = get_accessible_story(request, slug, defer_compiled=True)
    if isinstance(story, HttpResponse):
        return story

    if story.cover_thumbnail_id is None:
        return HttpResponse(status=404)
    thumbnail = ThumbnailFiles.objects.filter(pk=story.cover_thumbnail_id).only("sha256_hash", "small_thumb").first()
    if thumbnail is None or not thumbnail.small_thumb:
        return HttpResponse(status=404)

    etag = f'"{thumbnail.sha256_hash}"'
    response = get_conditional_response(request, etag=etag) or HttpResponse(bytes(thumbnail.small_thumb), content_type="image/jpeg")
    response["ETag"] = etag
    response["Cache-Control"] = _story_cache_control(story)
    response["Content-Disposition"] = f'inline; filename="{story.slug}-cover.jpg"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def upload(request: WSGIRequest) -> HttpResponse:
    """Upload a new compiled Ink story.

    Gated to can_upload_story() (staff/superuser, per the plan's decision)
    rather than every authenticated user. On successful validation, a new
    Story row is created with is_public=False by default (per the plan) —
    the owner opts into sharing afterward via edit().
    A cover is not set here: it comes from the game's own bundle, read and
    thumbnailed at ingestion.

    Args:
        request: The incoming request. POST: "title" (str). FILES:
            "story_file" (the compiled .ink.json).

    Returns:
        A redirect to the new story's play page on success; the upload
        form (re-rendered with errors) on validation failure or GET.
    """
    if not can_upload_story(request.user):
        return HttpResponse(status=403)

    errors: list[str] = []
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        upload_file = request.FILES.get("story_file")
        if not title:
            errors.append("Title is required.")
        errors.extend(title_errors(title))
        if upload_file is None:
            errors.append("A compiled .ink.json file is required.")
        elif upload_file.size is not None and upload_file.size > settings.MAX_STORY_UPLOAD_BYTES:
            errors.append(f"File is too large (max {settings.MAX_STORY_UPLOAD_BYTES:,} bytes).")
        else:
            data, validation_errors = validate_story_upload(upload_file.read()) if upload_file else (None, [])
            errors.extend(validation_errors)
            if data is not None and not errors:
                story = create_story_from_compiled_json(request.user, title, data)
                return redirect("if_play", slug=story.slug)

    return render(request, "interactive_fiction/upload.jinja", {"errors": errors, "user": request.user}, using="Jinja2")


def _apply_story_file_replacement(request: WSGIRequest, story: Story) -> list[str]:
    """Validate and apply an optional "story_file" replacement upload onto `story`.

    Args:
        request: The incoming request. FILES: optional "story_file".
        story: The story being edited — mutated in place (compiled_json,
            ink_version) on success; left untouched on any error.

    Returns:
        A list of validation errors (empty if there was no upload, or it
        was valid and applied).
    """
    upload_file = request.FILES.get("story_file")
    if upload_file is None:
        return []
    if upload_file.size is not None and upload_file.size > settings.MAX_STORY_UPLOAD_BYTES:
        return [f"File is too large (max {settings.MAX_STORY_UPLOAD_BYTES:,} bytes)."]

    data, errors = validate_story_upload(upload_file.read())
    if data is not None and not errors:
        story.compiled_json = data
        story.ink_version = str(data.get("inkVersion", ""))
    return errors


@login_required
def edit(request: WSGIRequest, slug: str) -> HttpResponse:
    """Replace a story's compiled_json, retitle it, and manage sharing.

    A story played from a bundle takes its title and content from the
    bundle at every scan, so only its visibility can be changed here.

    Re-uploading a revised .ink.json goes through the same validation as
    upload() (JSON structure, inkVersion, unbound-EXTERNAL check). Existing
    players' CurrentGame/SaveState rows are left untouched here — a stored
    state whose path no longer resolves against the new compiled_json is
    repaired lazily on next load, not here (deferred; see the plan's
    Save-compatibility repair section). A cover is not set here: it comes
    from the game's own bundle, thumbnailed at ingestion.

    Args:
        request: The incoming request. POST: "title" (optional, str),
            "is_public" (optional checkbox). FILES: "story_file"
            (optional — omit to edit title/visibility only, without
            replacing content).

    Returns:
        The edit form (GET, or POST with errors); a redirect back to the
        edit form on success.

    Raises:
        Http404: If no Story matches slug.
    """
    story = get_object_or_404(Story.objects.defer("compiled_json"), slug=slug)
    if story.owner_id != request.user.pk and not request.user.is_superuser:
        return HttpResponse(status=403)

    is_from_bundle = story.bundle_path is not None
    errors: list[str] = []
    if request.method == "POST":
        if not is_from_bundle:
            errors.extend(_apply_story_file_replacement(request, story))
            title = request.POST.get("title", "").strip()
            errors.extend(title_errors(title))
            if title and not errors:
                story.title = title
        story.is_public = bool(request.POST.get("is_public"))

        if not errors:
            story.save()
            return redirect("if_edit", slug=story.slug)

    return render(
        request,
        "interactive_fiction/edit.jinja",
        {"story": story, "errors": errors, "user": request.user, "is_from_bundle": is_from_bundle},
        using="Jinja2",
    )
