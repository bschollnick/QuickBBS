"""A panel action section in the web player: story actions run as interludes.

Uses the same `game_with_actions` fixture as the desktop player's
`TakeActionTests` (if_player/tests/test_player_api.py).
"""

from __future__ import annotations

import re

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string

from interactive_fiction.models import CurrentGame, Story
from interactive_fiction.tests.fixture_games import FIXTURES, FixtureGame, FixtureGamePageTestCase
from quickbbs.tests.albums_root import AlbumsRootTestCase

ACTIONS_GAME = FixtureGame(folder=FIXTURES / "game_with_actions", package="actionsgame", submodules=("sidebar",))
LABEL_INPUT = re.compile(rb'name="label" value="([^"]+)"')


def _labels(content: bytes) -> list[str]:
    """The action labels drawn in the page, in order."""
    return [match.decode() for match in LABEL_INPUT.findall(content)]


class TakeActionTests(FixtureGamePageTestCase):
    """A trusted three-column game whose panel slot lists its companion's actions."""

    GAME = ACTIONS_GAME
    USERNAME = "shopper"
    TITLE = "Actions Game"

    def _take(self, group: str, label: str, turn_count: int | None = None) -> object:
        data = {"group": group, "label": label, "turn_count": self._turn_count() if turn_count is None else turn_count}
        return self.client.post(f"/if/{self.story.slug}/take-action/", data, secure=True, HTTP_HX_REQUEST="true")

    def test_the_page_lists_the_actions_in_the_slot(self):
        """The same actions, in the same order, as the desktop player shows."""
        self.assertIn(b"Companions", self.page.content)
        self.assertEqual(_labels(self.page.content), ["Talk to Sam", "Send Sam home", "Check the time"])

    def test_a_tab_switch_lists_the_actions_too(self):
        """A tab switch lists the actions too."""
        response = self.client.get(f"/if/{self.story.slug}/panel/main/", secure=True)
        self.assertEqual(_labels(response.content), ["Talk to Sam", "Send Sam home", "Check the time"])

    def test_an_action_runs_as_a_turn_and_returns_to_the_scene(self):
        """An action runs as a turn and returns to the scene."""
        before = self._turn_count()
        response = self._take("sam", "Talk to Sam")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Sam grins.", response.content)
        self.assertIn(b"Browse", response.content)
        self.assertIn(b"Leave", response.content)
        self.assertEqual(self._turn_count(), before + 1)
        saved = CurrentGame.objects.get(user=self.user, story=self.story).state
        self.assertEqual(saved["transcript"][-1]["chosen_label"], "Talk to Sam")
        self.assertEqual(saved["interludes"], [])

    def test_the_panel_is_refreshed_after_an_action(self):
        """The panel is refreshed after an action."""
        response = self._take("sam", "Send Sam home")
        self.assertIn(b'id="if-game-panel" class="if-game-panel" hx-swap-oob="true"', response.content)
        self.assertEqual(_labels(response.content), ["Check the time"])

    def test_the_scene_carries_on_after_an_action(self):
        """The scene carries on after an action."""
        self._take("", "Check the time")
        response = self.client.post(f"/if/{self.story.slug}/play/", {"choice": 0, "turn_count": self._turn_count()}, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You browse.", response.content)

    def test_an_action_not_offered_now_is_refused(self):
        """An action not offered now is refused."""
        before = self._turn_count()
        self.assertEqual(self._take("sam", "Dance").status_code, 400)
        self._take("sam", "Send Sam home")
        self.assertEqual(self._take("sam", "Talk to Sam").status_code, 400)
        self.assertEqual(self._turn_count(), before + 1)

    def test_a_stale_turn_count_is_rejected(self):
        """A stale turn count is rejected with the notice that replaces the story, which the page swaps in on a 409."""
        before = self._turn_count()
        response = self._take("sam", "Talk to Sam", turn_count=before + 5)
        self.assertEqual(response.status_code, 409)
        self.assertIn(b'<div id="if-play-content">', response.content)
        self.assertIn(b"This story has moved on", response.content)
        self.assertIn(b"event.detail.xhr.status !== 409", self.page.content)
        self.assertEqual(self._turn_count(), before)

    def test_undo_restores_the_turn_before_the_action(self):
        """Undo restores the turn before the action."""
        self._take("sam", "Send Sam home")
        response = self.client.post(f"/if/{self.story.slug}/undo/", {}, secure=True, HTTP_HX_REQUEST="true")
        self.assertEqual(_labels(response.content), ["Talk to Sam", "Send Sam home", "Check the time"])


class PanelCommandReactionTests(FixtureGamePageTestCase):
    """A panel command answering a knot plays it as a turn; a message-only command replays nothing."""

    GAME = ACTIONS_GAME
    USERNAME = "shopper"
    TITLE = "Actions Game"

    def _command(self, command_id: str, turn_count: int | None = None) -> object:
        data = {"turn_count": self._turn_count() if turn_count is None else turn_count}
        return self.client.post(f"/if/{self.story.slug}/panel-command/{command_id}/bell/", data, secure=True, HTTP_HX_REQUEST="true")

    def _saved(self) -> dict:
        return CurrentGame.objects.get(user=self.user, story=self.story).state

    def test_a_knot_answer_plays_its_reaction_as_a_turn(self):
        """The reaction's text, a new turn, the label in the transcript and the message in the panel."""
        before = self._turn_count()
        response = self._command("ring")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"The bell rings and Sam leaves.", response.content)
        self.assertIn(b"You ring the bell.", response.content)
        self.assertEqual(self._turn_count(), before + 1)
        self.assertEqual(self._saved()["transcript"][-1]["chosen_label"], "Ring the bell")

    def test_the_reaction_shows_the_scene_again_with_fresh_choices(self):
        """The reaction diverts back to the scene, so the panel and choices are re-evaluated."""
        response = self._command("ring")
        self.assertIn(b"Browse", response.content)
        self.assertEqual(_labels(response.content), ["Check the time"])

    def test_a_message_only_command_does_not_replay_the_turn(self):
        """No turn, and the scene's own assignment does not run again."""
        before_turn, before_shows = self._turn_count(), self._saved()["globals"]["scene_shows"]
        response = self._command("look")
        self.assertIn(b"A brass bell.", response.content)
        self.assertEqual(self._turn_count(), before_turn)
        self.assertEqual(self._saved()["globals"]["scene_shows"], before_shows)

    def test_a_reaction_can_be_undone(self):
        """Undo returns to the turn before the command."""
        self._command("ring")
        response = self.client.post(f"/if/{self.story.slug}/undo/", {}, secure=True, HTTP_HX_REQUEST="true")
        self.assertEqual(_labels(response.content), ["Talk to Sam", "Send Sam home", "Check the time"])

    def test_a_stale_command_is_rejected(self):
        """The concurrent-tab guard applies to a reaction as to a choice."""
        before = self._turn_count()
        self.assertEqual(self._command("ring", turn_count=before + 5).status_code, 409)
        self.assertEqual(self._turn_count(), before)


class ActionSectionTemplateTests(AlbumsRootTestCase):
    """What play_panel_actions.jinja draws for a filled action section, and play_panel_section.jinja for a collapsible list."""

    def setUp(self):
        """Create the story and its viewer."""
        super().setUp()
        user = get_user_model().objects.create_user(username="viewer", password="pw")
        self.story = Story.objects.create(owner=user, title="Shown", slug="shown-story", compiled_json={"inkVersion": 21, "root": []})

    def _render(self, **extra: object) -> str:
        section = {
            "heading": "Companions",
            "layout": "actions",
            "knot": "companion_actions",
            "empty_text": "Nobody is with you.",
            "groups": [
                {
                    "id": "sam",
                    "image_urls": ["/if/shown-story/image/sam-face.png/"],
                    "actions": [{"group": "sam", "label": "Talk to Sam", "target": "x"}],
                }
            ],
        }
        context = {"story": self.story, "turn_count": 3, "panel_sections": [], "panel_slots": [section], **extra}
        return render_to_string("interactive_fiction/play_panel.jinja", context, using="Jinja2")

    def test_a_group_row_shows_its_picture(self):
        """A group row shows its picture."""
        self.assertIn('<img class="if-panel-row-image" src="/if/shown-story/image/sam-face.png/"', self._render())

    def test_a_collapsible_list_section_is_folded_details(self):
        """A collapsible list section is a <details> keyed by story and heading, with no `open`; others keep their <h3>."""
        cheats = {"heading": "Cheats", "rows": [{"label": "Cheats Enabled", "actions": []}], "collapsible": True}
        plain = {"heading": "Here", "rows": [], "empty_text": "No one else is here."}
        context = {"story": self.story, "turn_count": 3, "panel_sections": [cheats, plain]}
        drawn = render_to_string("interactive_fiction/play_panel.jinja", context, using="Jinja2")
        self.assertIn('<details class="if-panel-section" data-fold-key="shown-story:Cheats">', drawn)
        self.assertIn('<summary class="if-panel-heading">Cheats</summary>', drawn)
        self.assertNotIn(" open", drawn.split("<details", 1)[1].split(">", 1)[0])
        self.assertIn('<h3 class="if-panel-heading">Here</h3>', drawn)
        self.assertEqual(drawn.count("<details"), drawn.count("</details>"))

    def test_the_end_of_the_story_disables_every_action(self):
        """The end of the story disables every action."""
        self.assertNotIn("disabled", self._render(done=False))
        self.assertIn("disabled", self._render(done=True))
