"""Tests for FiletypeLoaderMiddleware in sync and async mode."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from unittest import mock

import pytest
from asgiref.sync import iscoroutinefunction
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.test import TestCase
from django.utils.module_loading import import_string

from filetypes import middleware as filetypes_middleware
from filetypes.middleware import FiletypeLoaderMiddleware

pytestmark = pytest.mark.api


def test_sync_mode_loads_once() -> None:
    """Under WSGI the first request loads the filetypes and later ones do not."""
    middleware = FiletypeLoaderMiddleware(lambda request: HttpResponse("page"))
    assert not iscoroutinefunction(middleware)
    with mock.patch.object(filetypes_middleware, "load_filetypes") as load:
        responses = [middleware(HttpRequest()) for _ in range(2)]
    load.assert_called_once_with()
    assert [response.content for response in responses] == [b"page", b"page"]


def test_async_mode_loads_once() -> None:
    """Under ASGI the instance is awaitable, and only the first request loads the filetypes."""

    async def page(request: HttpRequest) -> HttpResponse:
        return HttpResponse("page")

    middleware = FiletypeLoaderMiddleware(page)
    assert iscoroutinefunction(middleware)

    async def two_requests() -> list[bytes]:
        return [(await middleware(HttpRequest())).content for _ in range(2)]

    with mock.patch.object(filetypes_middleware, "load_filetypes") as load:
        contents = asyncio.run(two_requests())
    load.assert_called_once_with()
    assert contents == [b"page", b"page"]


def test_every_middleware_supports_async() -> None:
    """A sync-only middleware makes Django hold a thread for the whole of each ASGI request."""
    sync_only = [path for path in settings.MIDDLEWARE if not getattr(import_string(path), "async_capable", False)]
    assert not sync_only


class TestFullAsyncChain(TestCase):
    """Requests through all the installed middleware, the way an ASGI server sends them."""

    async def test_page_and_missing_page(self) -> None:
        """A view that reads the session and the user works, and a missing page is a 404."""
        response = await self.async_client.get("/accounts/login/", secure=True)
        assert response.status_code == HTTPStatus.OK
        assert (await self.async_client.get("/no_such_page/", secure=True)).status_code == HTTPStatus.NOT_FOUND
