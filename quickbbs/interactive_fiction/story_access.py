"""The story lookup and access check that every story view runs first."""

from __future__ import annotations

from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpResponse
from django.shortcuts import get_object_or_404

from interactive_fiction.models import Story, user_can_access


def get_accessible_story(request: WSGIRequest, slug: str, *, defer_compiled: bool = False) -> Story | HttpResponse:
    """Look up an available story by slug and enforce `user_can_access()`.

    Args:
        request: The incoming request.
        slug: The story's slug.
        defer_compiled: Whether to defer loading `compiled_json`, for views
            that never read the Ink graph (media serving, save slots).

    Returns:
        The story, or a 403 `HttpResponse` that the caller returns as it is.

    Raises:
        Http404: If no available story matches the slug.
    """
    queryset = Story.objects.defer("compiled_json") if defer_compiled else Story.objects
    story = get_object_or_404(queryset, slug=slug, is_available=True)
    if not user_can_access(story, request.user):
        return HttpResponse(status=403)
    return story
