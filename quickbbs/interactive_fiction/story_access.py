"""The story lookup and checks that every story view runs first, and the messages that refuse a request."""

from __future__ import annotations

from typing import Any

from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string

from interactive_fiction.engine_services import plugin_denied_html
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


def is_htmx(request: WSGIRequest) -> bool:
    """Return whether htmx sent the request and swaps the answer into a page that is already open."""
    return request.headers.get("HX-Request") == "true"


def story_message_response(request: WSGIRequest, story: Story, template_name: str, *, status: int, **context: Any) -> HttpResponse:
    """Answer with a message shown in place of the story.

    Args:
        request: The incoming request.
        story: The story the message is about.
        template_name: The partial that holds the message; its outer
            element is `#if-play-content`.
        status: The response's status.
        **context: What the partial needs besides `story` and `user`.

    Returns:
        The partial alone for an htmx request, else a whole page around it.
    """
    page = template_name if is_htmx(request) else "interactive_fiction/play_message.jinja"
    values = {"story": story, "user": request.user, "message_template": template_name, **context}
    return HttpResponse(render_to_string(page, values, request=request, using="Jinja2"), status=status)


def get_playable_story(request: WSGIRequest, slug: str, *, defer_compiled: bool = False) -> Story | HttpResponse:
    """Look up a story as `get_accessible_story()` does, refusing one whose plugins are not approved.

    A game that declares plugins is designed around them. Started untrusted
    it binds nothing and every EXTERNAL falls through to its Ink stub, so
    each view that starts, advances or loads a game uses this lookup.

    Args:
        request: The incoming request.
        slug: The story's slug.
        defer_compiled: As for `get_accessible_story()`.

    Returns:
        The story, or a response that the caller returns as it is: 403, or
        the 409 "not ready to play" message.

    Raises:
        Http404: If no available story matches the slug.
    """
    story = get_accessible_story(request, slug, defer_compiled=defer_compiled)
    if isinstance(story, HttpResponse) or story.is_engine_trusted or not story.game_required_plugins:
        return story
    return story_message_response(
        request, story, "interactive_fiction/play_plugins_denied.jinja", status=409, plugin_denied_html=plugin_denied_html(story)
    )
