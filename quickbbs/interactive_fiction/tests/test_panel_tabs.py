"""Panel tabs and row actions in the web player: what the game is given, and which tab stays open."""

from __future__ import annotations

import copy

from interactive_fiction.models import CurrentGame
from interactive_fiction.tests.fixture_games import FIXTURES, FixtureGame, FixtureGamePageTestCase
from interactive_fiction.tests.test_take_exit import TAGGED_EXITS_GAME

TABS_GAME = FixtureGame(folder=FIXTURES / "game_with_tabs", package="tabsgame", submodules=("sidebar",))
OPEN_CHARTS = {"panel_tab": "charts", "panel_game_tab": "notes"}


class PanelTabTests(FixtureGamePageTestCase):
    """A game with two tabs whose rows follow a true/false global."""

    GAME = TABS_GAME
    USERNAME = "navigator"
    TITLE = "Tabs Game"

    def _get(self, path: str) -> bytes:
        return self.client.get(f"/if/{self.story.slug}/{path}/", secure=True).content

    def _choose(self, choice: int, **tabs: str) -> bytes:
        data = {"choice": choice, "turn_count": self._turn_count(), **tabs}
        return self.client.post(f"/if/{self.story.slug}/play/", data, secure=True, HTTP_HX_REQUEST="true").content

    def test_a_false_global_is_false_in_a_tab_and_in_a_row_action(self):
        """The game reads the story's own value, as on the play page."""
        self.assertIn(b"The lamp is dark.", self.page.content)
        self.assertIn(b"The lamp is dark.", self._get("panel/charts"))
        self.assertIn(b"Dark.", self._get("panel-action/look/lamp"))

    def test_a_tab_switch_draws_that_tab_and_records_the_games_own(self):
        """The panel carries both tabs, which the page sends back with a turn."""
        html = self._get("panel/charts")
        self.assertIn(b'<h3 class="if-panel-heading">Charts</h3>', html)
        self.assertIn(b'data-open-tab="charts" data-game-tab="notes"', html)

    def test_the_readers_tab_stays_open_after_a_turn(self):
        """A turn sent with the reader's tab redraws the panel on it."""
        self.assertIn(b'<h3 class="if-panel-heading">Charts</h3>', self._choose(0, **OPEN_CHARTS))

    def test_a_turn_without_a_tab_shows_the_games_own(self):
        """The game's selection is the default, and an unknown tab leaves it."""
        self.assertIn(b'<h3 class="if-panel-heading">Notes</h3>', self._choose(0))
        self.assertIn(b'<h3 class="if-panel-heading">Notes</h3>', self._choose(0, panel_tab="missing", panel_game_tab="notes"))

    def test_a_tab_the_game_selects_replaces_the_readers(self):
        """The story opens the charts on this turn, so the notes the reader had open give way."""
        self.assertIn(b'data-open-tab="charts" data-game-tab="charts"', self._choose(1, panel_tab="notes", panel_game_tab="notes"))

    def test_a_tab_or_row_action_refuses_a_save_it_cannot_read(self):
        """A save from a newer format gets the same message as the play page."""
        CurrentGame.objects.filter(user=self.user, story=self.story).update(state={"save_format_version": 999})
        for path in ("panel/charts", "panel-action/look/lamp"):
            response = self.client.get(f"/if/{self.story.slug}/{path}/", secure=True, HTTP_HX_REQUEST="true")
            self.assertEqual(response.status_code, 409)
            self.assertIn(b"cannot be opened", response.content)

    def test_a_tab_without_a_game_is_not_found(self):
        """With no game in progress there is no panel to draw."""
        CurrentGame.objects.filter(user=self.user, story=self.story).delete()
        self.assertEqual(self.client.get(f"/if/{self.story.slug}/panel/charts/", secure=True).status_code, 404)


class CompassTabTests(FixtureGamePageTestCase):
    """A game whose panel has a compass and no action or followers section."""

    GAME = TAGGED_EXITS_GAME
    USERNAME = "rambler"
    TITLE = "Compass Tab Game"

    def test_a_tab_switch_draws_the_plays_pages_exits(self):
        """An exit is named from its choice, and is disabled once the choice is gone."""
        path = f"/if/{self.story.slug}/panel/main/"
        self.assertIn(b">Garden<", self.client.get(path, secure=True).content)

        game = CurrentGame.objects.get(user=self.user, story=self.story)
        state = copy.deepcopy(game.state)
        state["current_choices"] = state["current_choices"][:1]
        game.state = state
        game.save(update_fields=["state"])
        exit_form = self.client.get(path, secure=True).content.split(b'value="position:s"')[1].split(b"</form>")[0]
        self.assertIn(b"disabled", exit_form)
