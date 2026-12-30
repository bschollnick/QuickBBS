"""Pages shown instead of the story, the tab guard after an undo, save labels and uploads, media headers, and admin lists."""

from __future__ import annotations

import importlib
import json
import os
from html.parser import HTMLParser
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from if_session.game_saves import SAVE_ENVELOPE_VERSION

from interactive_fiction import story_views, urls
from interactive_fiction.models import CurrentGame, SaveState, Story, StoryAccess
from interactive_fiction.story_creation import RESERVED_STORY_SLUGS, unique_story_slug
from interactive_fiction.tests.test_bundle_serving import A_VIDEO_TAG, AN_IMAGE_TAG, BundleServingTestCase
from interactive_fiction.views import turn_token

HTMX = {"HX-Request": "true"}
COMPILED_JSON = json.loads((Path(__file__).parent / "fixtures" / "section3_choices.ink.json").read_text(encoding="utf-8"))


class _Forms(HTMLParser):
    """Collects the attributes of every form."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.forms: list[dict[str, str | None]] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "form":
            self.forms.append(dict(attrs))


class ChoicesStoryTestCase(TestCase):
    """A superuser and a public two-choice story."""

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username="message_player", password="pw")
        self.story = Story.objects.create(owner=self.user, title="Choices", slug="choices", compiled_json=COMPILED_JSON, is_public=True)
        self.client = Client()
        self.client.force_login(self.user)

    def _get(self, path: str = ""):
        return self.client.get(f"/if/choices/{path}", secure=True)

    def _post(self, path: str, data: dict | None = None, **headers: str):
        return self.client.post(f"/if/choices/{path}", data or {}, secure=True, headers=headers)

    def _game(self) -> CurrentGame:
        return CurrentGame.objects.get(user=self.user, story=self.story)


class MessagePageTests(ChoicesStoryTestCase):
    """A message replaces the whole page on a full load, and only the story for htmx."""

    def test_a_game_with_unapproved_plugins_is_refused_on_every_route(self):
        """The first page is a styled page; no route starts or advances the game."""
        self._get()
        Story.objects.update(game_required_plugins=["whereabouts"])
        page = self._get()
        self.assertContains(page, "is not ready to play", status_code=409)
        self.assertContains(page, "<html", status_code=409)
        before = self._game().state
        for path in ("restart/", "play/", "undo/", "take-exit/", "take-action/", "new-game/submit/", "saves/quickload/"):
            with self.subTest(path=path):
                response = self._post(path, {"choice": 0, "turn_count": self._game().turn_count}, **HTMX)
                self.assertNotContains(response, "<html", status_code=409)
        self.assertEqual(self._game().state, before)

    def test_an_unreadable_game_offers_a_restart_that_works(self):
        """The page is styled, and its form starts a new game."""
        self._get()
        game = self._game()
        game.state = {**game.state, "save_format_version": 99}
        game.save()
        page = self._get()
        self.assertContains(page, "<html", status_code=409)
        self.assertContains(page, 'action="/if/choices/restart/"', status_code=409)
        self.assertEqual(self._post("saves/quicksave/", **HTMX).status_code, 409)
        self.assertRedirects(self._post("restart/"), "/if/choices/", fetch_redirect_response=False)
        self.assertEqual(self._get().status_code, 200)

    def test_an_unreadable_slot_does_not_offer_to_replace_the_game(self):
        """The game in progress is not the save that was refused."""
        self._get()
        SaveState.objects.create(user=self.user, story=self.story, slot=0, state={**self._game().state, "save_format_version": 99})
        self.assertNotContains(self._post("saves/0/load/"), "Starting a new game", status_code=409)


class TabGuardTests(ChoicesStoryTestCase):
    """The guard tells apart two turns that share a turn count."""

    def test_a_tab_from_before_an_undo_is_refused(self):
        """Undo and another choice bring back the same count on a different path."""
        self._get()
        start = self._game().turn_count
        self._post("play/", {"choice": 0, "turn_count": start}, **HTMX)
        old_token = turn_token(self._game().state)
        old_count = self._game().turn_count
        self._post("undo/", **HTMX)
        self._post("play/", {"choice": 1, "turn_count": start}, **HTMX)
        self.assertEqual(self._game().turn_count, old_count)
        stale = self._post("play/", {"choice": 0, "turn_count": old_count, "turn_token": old_token}, **HTMX)
        self.assertContains(stale, "moved on", status_code=409)

    def test_the_token_on_the_page_is_accepted(self):
        """The value drawn in the form is the one the guard computes from the stored row."""
        token = self._get().content.decode().split('name="turn_token" value="')[1].split('"')[0]
        self.assertEqual(self._post("play/", {"choice": 0, "turn_count": self._game().turn_count, "turn_token": token}, **HTMX).status_code, 200)


class SaveLabelTests(ChoicesStoryTestCase):
    """A label is data, whatever characters it holds."""

    def test_a_label_never_reaches_the_script(self):
        """The question is an attribute, and the script is the same for every label."""
        self._get()
        for label in ("Before the king's bridge", "x' + alert(1) + '"):
            with self.subTest(label=label):
                self._post("saves/0/save/", {"label": label})
                form = next(form for form in _Forms(self._get("saves/").content.decode()).forms if form["action"].endswith("/0/delete/"))
                self.assertEqual(form["onsubmit"], "return confirm(this.dataset.question);")
                self.assertIn(label, form["data-question"])

    def test_a_nul_character_is_left_out(self):
        """PostgreSQL refuses it."""
        self._get()
        self.assertEqual(self._post("saves/0/save/", {"label": "a\0b"}).status_code, 200)
        self.assertEqual(SaveState.objects.get().label, "ab")


class DamagedSaveUploadTests(ChoicesStoryTestCase):
    """An uploaded save is stored only when its game can be loaded and drawn."""

    def _upload(self, content: bytes):
        return self._post("saves/import/", {"slot": "1", "save_file": SimpleUploadedFile("save.json", content)})

    def _envelope(self, state: object) -> bytes:
        return json.dumps({"if_save_version": SAVE_ENVELOPE_VERSION, "game_id": "choices", "label": "", "state": state}).encode()

    def test_a_good_save_is_stored(self):
        """So is one with an earlier turn to undo to."""
        self._get()
        self._post("play/", {"choice": 0, "turn_count": self._game().turn_count}, **HTMX)
        self.assertEqual(self._upload(self._envelope(self._game().state)).status_code, 200)
        self.assertEqual(SaveState.objects.count(), 1)

    def test_a_save_holds_each_transcript_entry_once_and_undo_restores_it(self):
        """The opening's text is stored once, and undo gives back the transcript of the turn before."""
        self._get()
        opening = self._game().state["transcript"]
        self._post("play/", {"choice": 0, "turn_count": self._game().turn_count}, **HTMX)
        self.assertNotIn("transcript", self._game().state["previous_state"])
        self._post("undo/", {}, **HTMX)
        self.assertEqual(self._game().state["transcript"], opening)

    def test_a_damaged_save_is_refused(self):
        """Each answers 400 and stores nothing."""
        self._get()
        good = self._game().state
        damage: dict[str, dict] = {
            "NUL": {"globals": {"name": "\0"}},
            "text turn count": {"turn_count": "abc"},
            "huge turn count": {"turn_count": 10**12},
            "text transcript": {"transcript": "zzz"},
            "numbers in the transcript": {"transcript": [1, 2]},
            "a number as a choice": {"current_choices": [5]},
            "a list as plugin state": {"engine_state": []},
            "a damaged earlier turn": {"previous_state": {**good, "transcript": [1]}},
            "an earlier turn with too long a transcript": {"previous_state": {"shared_transcript": {"dropped": [], "kept": 99}}},
        }
        for name, fields in damage.items():
            with self.subTest(name):
                self.assertEqual(self._upload(self._envelope({**good, **fields})).status_code, 400)
        self.assertEqual(self._upload(b"[" * 200_000).status_code, 400)
        self.assertFalse(SaveState.objects.exists())


class StorySlugTests(ChoicesStoryTestCase):
    """Titles that used to give an unusable address."""

    def test_every_fixed_address_is_reserved(self):
        """A one-part route without a parameter would hide a story of that name."""
        fixed = {str(route.pattern).rstrip("/") for route in urls.urlpatterns if "<" not in str(route.pattern)} - {""}
        self.assertEqual(fixed, RESERVED_STORY_SLUGS)

    def test_reserved_and_long_titles(self):
        """A reserved name is numbered; a long one is cut, also when numbered."""
        self.assertEqual(unique_story_slug("Upload"), "upload-2")
        slug = unique_story_slug("b" * 80)
        Story.objects.create(owner=self.user, title="b", slug=slug, compiled_json={})
        self.assertEqual((len(slug), len(unique_story_slug("b" * 80))), (50, 50))

    def test_an_overlong_title_is_an_error_on_both_forms(self):
        """The form says so and nothing is stored."""
        story_file = SimpleUploadedFile("story.json", json.dumps(COMPILED_JSON).encode())
        response = self.client.post("/if/upload/", {"title": "c" * 256, "story_file": story_file}, secure=True)
        self.assertContains(response, "Title is too long")
        self.assertContains(self._post("edit/", {"title": "c" * 256}), "Title is too long")
        self.assertEqual(Story.objects.get().title, "Choices")


class StoryMediaTests(BundleServingTestCase):
    """What the media addresses serve, to whom, and how long it may be kept."""

    def _media(self, path: str, **headers: str):
        return self.client.get(f"/if/{self.story.slug}/{path}", secure=True, headers=headers)

    def test_only_pictures_and_videos_are_served(self):
        """The story, manifest and code in the bundle are not found."""
        for member in ("story.inkj", "manifest.yaml", "__init__.py"):
            for kind in ("image", "video"):
                self.assertEqual(self._media(f"{kind}/{member}/").status_code, 404)

    def test_an_unchanged_picture_is_not_sent_again(self):
        """The ETag answers 304; a private story's media stays in the visitor's own browser."""
        first = self._media(f"image/{AN_IMAGE_TAG}/")
        self.assertEqual(first["Cache-Control"], "public, no-cache")
        again = self._media(f"image/{AN_IMAGE_TAG}/", **{"If-None-Match": first["ETag"]})
        self.assertEqual((again.status_code, again.content), (304, b""))
        Story.objects.update(is_public=False)
        self.assertEqual(self._media(f"image/{AN_IMAGE_TAG}/")["Cache-Control"], "private, no-cache")

    def test_a_replaced_bundle_is_sent_at_once(self):
        """The ETag of the old file no longer matches."""
        old = self._media(f"image/{AN_IMAGE_TAG}/")["ETag"]
        changed = self.bundle.stat().st_mtime_ns + 1_000_000_000
        os.utime(self.bundle, ns=(changed, changed))
        self.assertEqual(self._media(f"image/{AN_IMAGE_TAG}/", **{"If-None-Match": old}).status_code, 200)

    def test_a_range_of_an_older_file_is_answered_whole(self):
        """If-Range protects a video that was replaced between two requests."""
        etag = self._media(f"video/{A_VIDEO_TAG}/")["ETag"]
        for if_range, status in ((etag, 206), ('"old"', 200)):
            self.assertEqual(self._media(f"video/{A_VIDEO_TAG}/", **{"Range": "bytes=0-9", "If-Range": if_range}).status_code, status)

    def test_a_bundled_story_keeps_its_title_on_the_edit_page(self):
        """The page says where the title comes from, and still changes the visibility."""
        page = self._media("edit/")
        self.assertContains(page, "comes from a game bundle")
        self.assertNotContains(page, 'name="title"')
        self.client.post(f"/if/{self.story.slug}/edit/", {"title": "Mine"}, secure=True)
        self.story.refresh_from_db()
        self.assertEqual((self.story.title, self.story.is_public), ("A Test Game", False))


class StoryMediaLoginTests(SimpleTestCase):
    """The media views follow `QUICKBBS_REQUIRE_LOGIN`, which is read when they are imported."""

    def test_a_visitor_is_sent_to_sign_in(self):
        """Each view redirects before it looks for the story, which would need the database."""
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        self.addCleanup(importlib.reload, story_views)
        with override_settings(QUICKBBS_REQUIRE_LOGIN=True):
            importlib.reload(story_views)
            for view, arguments in (
                (story_views.story_image, ("a", "b")),
                (story_views.story_video, ("a", "b")),
                (story_views.story_styles, ("a",)),
                (story_views.story_cover, ("a",)),
            ):
                self.assertEqual(view(request, *arguments).status_code, 302)


class LargeColumnTests(ChoicesStoryTestCase):
    """Lists leave the large JSON columns in the database."""

    def test_admin_lists_do_not_load_the_compiled_story(self):
        """Nor do they load a saved state."""
        CurrentGame.objects.create(user=self.user, story=self.story, state={})
        SaveState.objects.create(user=self.user, story=self.story, slot=0, state={})
        StoryAccess.objects.create(user=self.user, story=self.story)
        for model in ("story", "currentgame", "savestate", "storyaccess"):
            with self.subTest(model), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(reverse(f"admin:interactive_fiction_{model}_changelist"), secure=True).status_code, 200)
                for query in queries.captured_queries:
                    self.assertNotIn('"compiled_json"', query["sql"])
                    self.assertNotIn('"state"', query["sql"])
