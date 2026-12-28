"""The exits compass in the web player, and the panel refreshed on every turn.

Uses the same `game_with_exits` fixture as the desktop player's
`TakeExitTests` (if_player/tests/test_player_api.py), so the two players are
held to the same exits for the same game.
"""

from __future__ import annotations

import json
import re
import zipfile

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import Client, RequestFactory
from ink_engine.game_panel import exits_section

from interactive_fiction.engine_services import game_panel_context
from interactive_fiction.models import CurrentGame, Story
from interactive_fiction.tests.fixture_games import FIXTURES, FixtureGame, FixtureGamePageTestCase, create_trusted_story, prepare_fixture_game
from quickbbs.tests.albums_root import AlbumsRootTestCase

EXITS_GAME = FixtureGame(folder=FIXTURES / "game_with_exits", package="exitsgame", submodules=("plugins", "sidebar"), plugin="fixture_map")
TAGGED_EXITS_GAME = FixtureGame(
    folder=FIXTURES / "game_with_tagged_exits", package="taggedgame", submodules=("plugins", "sidebar"), plugin="fixture_map"
)
EXIT_ID_INPUT = re.compile(rb'name="exit_id" value="([^"]+)"')


class TakeTaggedExitTests(FixtureGamePageTestCase):
    """A compass that follows the story's tagged choices, as the desktop player's `TakeTaggedExitTests` checks."""

    GAME = TAGGED_EXITS_GAME
    USERNAME = "wanderer"
    TITLE = "Tagged Exits Game"

    def _take(self, exit_id: str) -> object:
        data = {"exit_id": exit_id, "turn_count": self._turn_count()}
        return self.client.post(f"/if/{self.story.slug}/take-exit/", data, secure=True, HTTP_HX_REQUEST="true")

    def test_the_compass_shows_the_choice_and_the_list_leaves_it_out(self):
        """The garden exit is labelled from its choice, whose text is not listed."""
        self.assertEqual([match.decode() for match in EXIT_ID_INPUT.findall(self.page.content)], ["position:s"])
        self.assertIn(b"Garden", self.page.content)
        self.assertNotIn(b"Go to the garden", self.page.content)

    def test_taking_the_exit_takes_its_choice(self):
        """The exit plays the garden as a turn and records the compass label; a long exit text stays listed."""
        before = self._turn_count()
        response = self._take("position:s")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You are in the garden.", response.content)
        self.assertIn(b"Go to the gazebo at the far end of the lawn", response.content)
        self.assertEqual(self._turn_count(), before + 1)
        transcript = CurrentGame.objects.get(user=self.user, story=self.story).state["transcript"]
        self.assertEqual(transcript[-1]["chosen_label"], "Garden")

    def _play_content(self, choices: list[dict], *, stalled: bool = False) -> str:
        request = RequestFactory().get("/")
        setattr(request, "htmx", False)
        context = {"story": self.story, "request": request, "sections": [], "choices": choices, "done": False, "stalled": stalled}
        return render_to_string("interactive_fiction/play_content.jinja", context, using="Jinja2")

    def test_a_turn_whose_choices_are_all_on_the_compass_is_not_stalled(self):
        """With no listed choice, the "no more choices" note follows `stalled`, which counts the compass's choices."""
        self.assertNotIn("no more choices", self._play_content([], stalled=False))
        self.assertIn("no more choices", self._play_content([], stalled=True))

    def test_a_linked_choice_is_taken_from_its_words_and_leaves_the_list(self):
        """A choice with a `link` id is a hidden button beside the numbered list; with only linked choices the list is hidden."""
        choices = [{"index": 0, "text": "Wait", "image_urls": [], "link": None}, {"index": 1, "text": "unlocked", "image_urls": [], "link": "room_1"}]
        html = self._play_content(choices)
        self.assertIn('data-choice-key="1">Wait', html)
        self.assertIn('<button type="submit" name="choice" value="1" data-link="room_1" hidden></button>', html)
        self.assertNotIn('data-choice-key="2"', html)
        self.assertIn('if-current-turn-fade" hidden>', self._play_content(choices[1:]))


class TakeExitTests(FixtureGamePageTestCase):
    """A trusted three-column game whose panel draws a compass of the room's exits."""

    GAME = EXITS_GAME
    USERNAME = "explorer"
    TITLE = "Exits Game"

    def _post(self, route: str, data: dict) -> object:
        return self.client.post(f"/if/{self.story.slug}/{route}/", data, secure=True, HTTP_HX_REQUEST="true")

    def _take(self, exit_id: str, turn_count: int | None = None) -> object:
        return self._post("take-exit", {"exit_id": exit_id, "turn_count": self._turn_count() if turn_count is None else turn_count})

    @staticmethod
    def _exit_ids(content: bytes) -> list[str]:
        return [match.decode() for match in EXIT_ID_INPUT.findall(content)]

    def test_the_page_draws_a_compass_of_the_room_exits(self):
        """The same exits, in the same order, as the desktop player shows for this room."""
        self.assertEqual(self._exit_ids(self.page.content), ["position:s", "position:up", "to:cellar"])

    def test_the_movement_choice_is_hidden_while_a_compass_is_drawn(self):
        """The story's GO choice is left out; Wait keeps its story index and is numbered 1."""
        self.assertIn(b"Wait", self.page.content)
        self.assertNotIn(b'value="1" class="button is-link if-choice-button"', self.page.content)
        self.assertIn(b'data-choice-key="1">Wait', self.page.content)

    def test_a_blocked_exit_is_drawn_but_disabled(self):
        """The sealed attic shows on the compass, but its button cannot be pressed."""
        up_form = self.page.content.split(b'value="position:up"')[1].split(b"</form>")[0]
        self.assertIn(b"disabled", up_form)

    def test_taking_an_exit_narrates_advances_and_refreshes_the_panel(self):
        """An exit is a real turn: travel text, arrival, a new turn count, a transcript entry, the new room's exits."""
        before = self._turn_count()
        response = self._take("position:s")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You step outside.", response.content)
        self.assertIn(b"You are in the garden.", response.content)
        self.assertEqual(self._turn_count(), before + 1)
        # The panel comes back out of band, showing the garden's exits.
        self.assertIn(b'id="if-game-panel" class="if-game-panel" hx-swap-oob="true"', response.content)
        self.assertEqual(self._exit_ids(response.content), ["position:n"])
        transcript = CurrentGame.objects.get(user=self.user, story=self.story).state["transcript"]
        self.assertEqual(transcript[-1]["chosen_label"], "the garden")

    def test_the_synthesized_way_back_can_be_taken(self):
        """The return exit add_missing_return_exits() made leads back, narrated."""
        self._take("position:s")
        back = self._take("position:n")
        self.assertIn(b"You go back inside.", back.content)
        self.assertIn(b"You are in the hall.", back.content)

    def test_an_ordinary_turn_refreshes_the_panel(self):
        """play_submit, not only a panel route, returns the panel for this turn."""
        self._take("position:s")
        response = self._post("play", {"choice": 0, "turn_count": self._turn_count()})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You are in the garden.", response.content)
        self.assertEqual(self._exit_ids(response.content), ["position:n"])

    def test_undo_refreshes_the_panel_to_the_earlier_room(self):
        """Undo returns the hall's exits along with the hall's text."""
        self._take("position:s")
        response = self._post("undo", {})
        self.assertEqual(self._exit_ids(response.content), ["position:s", "position:up", "to:cellar"])

    def test_a_blocked_exit_is_refused(self):
        """Posting a blocked exit's id is refused and the turn does not advance."""
        before = self._turn_count()
        self.assertEqual(self._take("position:up").status_code, 400)
        self.assertEqual(self._turn_count(), before)

    def test_an_exit_the_story_hides_is_refused(self):
        """The pantry's condition function answers false, so its exit is neither drawn nor taken."""
        self.assertNotIn("position:w", self._exit_ids(self.page.content))
        before = self._turn_count()
        self.assertEqual(self._take("position:w").status_code, 400)
        self.assertEqual(self._turn_count(), before)

    def test_an_exit_the_room_does_not_offer_is_refused(self):
        """An id the room does not offer, or none at all, is refused."""
        self.assertEqual(self._take("position:e").status_code, 400)
        self.assertEqual(self._take("").status_code, 400)

    def test_a_stale_turn_count_is_rejected(self):
        """The concurrent-tab guard applies to exits as it does to choices."""
        before = self._turn_count()
        self.assertEqual(self._take("position:s", turn_count=before + 5).status_code, 409)
        self.assertEqual(self._turn_count(), before)

    def test_the_end_of_the_story_disables_every_exit(self):
        """A passable exit is a live button until the story ends."""
        section = exits_section([{"to": "garden", "position": "s", "label": "the garden", "passable": True, "arrival_knot": "garden"}])
        context = {"story": self.story, "turn_count": 3, "panel_sections": [section]}

        def forms(done: bool) -> list[str]:
            html = render_to_string("interactive_fiction/play_panel.jinja", {**context, "done": done}, using="Jinja2")
            return [form for form in html.split("</form>")[:-1] if 'value="position:s"' in form]

        self.assertEqual(len(forms(done=False)), 1)
        self.assertNotIn("disabled", forms(done=False)[0])
        self.assertIn("disabled", forms(done=True)[0])


class ClassicLayoutTests(AlbumsRootTestCase):
    """A story whose layout draws no panel gets no panel fragment on a turn."""

    def test_a_turn_returns_no_panel(self):
        """A classic-layout story's turn response carries no panel, and keeps its GO choice."""
        user = get_user_model().objects.create_user(username="reader", password="pw")
        compiled = json.loads((EXITS_GAME.folder / "story.inkj").read_text(encoding="utf-8-sig"))
        story = Story.objects.create(owner=user, title="Plain", slug="plain-story", compiled_json=compiled, is_public=True)
        client = Client()
        client.force_login(user)
        client.get(f"/if/{story.slug}/", secure=True)
        turn_count = CurrentGame.objects.get(user=user, story=story).turn_count
        response = client.post(f"/if/{story.slug}/play/", {"choice": 0, "turn_count": turn_count}, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"if-game-panel", response.content)
        # Without a compass, the story's own movement choice stays in the list.
        self.assertIn(b"GO", response.content)


class BundledGamePanelTests(AlbumsRootTestCase):
    """A game published as a `.zip` whose file name differs from the package it holds still draws its panel."""

    def test_the_panel_comes_from_the_package_inside_the_bundle(self):
        """The bundle `exits_bundle.zip` holds the package `exitsgame`, whose `sidebar.py` gives the panel."""
        bundle = prepare_fixture_game(self, EXITS_GAME).parent / "exits_bundle.zip"
        bundle.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(bundle, "w") as archive:
            for path in EXITS_GAME.folder.iterdir():
                if path.is_file():
                    archive.write(path, f"{EXITS_GAME.package}/{path.name}")
        owner = get_user_model().objects.create_user(username="bundled", password="pw")
        story = create_trusted_story(EXITS_GAME, owner=owner, title="Bundled Exits Game", source=bundle)
        engine_state = {"fixture_map": {}}
        panel = game_panel_context(story, engine_state, {"current_location": "hall"})
        self.assertIsNotNone(panel)
