"""A side-panel action that uses up an item: the scene's choice gated on it goes when the action returns.

Uses the same `game_with_item_action` fixture as the desktop player's
`ItemActionTests` (if_player/tests/test_player_api.py).
"""

from __future__ import annotations

import re

from interactive_fiction.models import CurrentGame
from interactive_fiction.tests.fixture_games import FIXTURES, FixtureGame, FixtureGamePageTestCase

ITEM_GAME = FixtureGame(folder=FIXTURES / "game_with_item_action", package="itemgame", submodules=("plugins", "sidebar"), plugin="fixture_pack")
CHOICE_BUTTON = re.compile(rb'class="button is-link if-choice-button"[^>]*>([^<]+)<')


class ItemActionTests(FixtureGamePageTestCase):
    """A trusted game whose cellar offers "Light the lantern" while the pack holds it."""

    GAME = ITEM_GAME
    USERNAME = "caver"
    TITLE = "Item Game"

    def _saved(self) -> dict:
        return CurrentGame.objects.get(user=self.user, story=self.story).state

    def _lend_the_lantern(self) -> object:
        data = {"group": "sam", "label": "Lend Sam the lantern", "turn_count": self._saved()["turn_count"]}
        return self.client.post(f"/if/{self.story.slug}/take-action/", data, secure=True, HTTP_HX_REQUEST="true")

    def test_the_cellar_offers_the_lantern_while_the_pack_holds_it(self):
        """The scene before the action."""
        self.assertIn(b"Light the lantern", self.page.content)

    def test_using_up_the_item_removes_the_choice_gated_on_it(self):
        """The action's text, then the cellar's choices without the lantern."""
        response = self._lend_the_lantern()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You hand Sam the lantern.", response.content)
        self.assertIn(b"Go back up", response.content)
        self.assertNotIn(b"Light the lantern", response.content)

    def test_the_scene_s_own_effects_happen_once(self):
        """The cellar's assignment is not repeated by the re-evaluation, and the pack is empty once."""
        self._lend_the_lantern()
        saved = self._saved()
        self.assertEqual(saved["globals"]["cellar_visits"], 1)
        self.assertEqual(saved["engine_state"]["fixture_pack"], {"items": []})

    def test_the_scene_carries_on_after_the_action(self):
        """The choice left is the scene's own, and it plays."""
        self._lend_the_lantern()
        response = self.client.post(f"/if/{self.story.slug}/play/", {"choice": 0, "turn_count": self._saved()["turn_count"]}, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"You climb back up.", response.content)
