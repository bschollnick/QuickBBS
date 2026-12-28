"""The playthrough harness takes the compass's exits as a player does, on the `game_with_exits` fixture."""

from __future__ import annotations

from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from ink_engine.engine import InkRuntimeState, load_list_defs, load_story_root

from interactive_fiction.engine_services import bindings_for
from interactive_fiction.management.commands import playthrough_harness
from interactive_fiction.management.commands.playthrough_harness import passable_exits
from interactive_fiction.tests.fixture_games import create_trusted_story, install_fixture_game
from interactive_fiction.tests.test_take_exit import EXITS_GAME, TAGGED_EXITS_GAME
from quickbbs.tests.albums_root import AlbumsRootTestCase


class PlaythroughHarnessExitTests(AlbumsRootTestCase):
    """The hall offers only Wait and GO; the story ends only in the cellar or the pantry, which exits reach."""

    def setUp(self):
        super().setUp()
        game_dir = install_fixture_game(self, EXITS_GAME)
        owner = get_user_model().objects.create_user(username="harness", password="pw")
        self.story = create_trusted_story(EXITS_GAME, owner=owner, title="Exits Game", source=game_dir / "story.inkj")

    def test_every_run_reaches_an_ending_through_an_exit(self):
        """Each run ends in the cellar or the pantry, through `take_panel_exit()`; the bare GO choice is never picked."""
        output = StringIO()
        with mock.patch.object(playthrough_harness, "take_panel_exit", wraps=playthrough_harness.take_panel_exit) as taken:
            call_command("playthrough_harness", self.story.pk, runs=4, steps=60, seed=1, stdout=output)
        self.assertIn("Endings reached: 4.", output.getvalue())
        endings = [call.args[1]["arrival_knot"] for call in taken.call_args_list if call.args[1]["arrival_knot"] in ("cellar", "pantry")]
        self.assertEqual(len(endings), 4)

    def test_an_exit_the_story_hides_is_not_offered(self):
        """The pantry is offered only while `pantry_open()` answers true, and the sealed attic never."""
        engine_state: dict = {}
        compiled = self.story.compiled_json
        state = InkRuntimeState(load_story_root(compiled), load_list_defs(compiled), engine_bindings=bindings_for(self.story, engine_state))
        state.continue_story()
        self.assertEqual({exit_["arrival_knot"] for exit_ in passable_exits(self.story, engine_state, state)}, {"garden", "cellar"})
        state.globals["pantry_unlocked"] = True
        self.assertEqual({exit_["arrival_knot"] for exit_ in passable_exits(self.story, engine_state, state)}, {"garden", "cellar", "pantry"})


class PlaythroughHarnessTaggedExitTests(AlbumsRootTestCase):
    """The tagged-exits game ends only in the gazebo, whose exit the compass leaves listed."""

    def setUp(self):
        super().setUp()
        game_dir = install_fixture_game(self, TAGGED_EXITS_GAME)
        owner = get_user_model().objects.create_user(username="harness", password="pw")
        self.story = create_trusted_story(TAGGED_EXITS_GAME, owner=owner, title="Tagged Exits Game", source=game_dir / "story.inkj")

    def test_every_run_reaches_the_ending(self):
        """Exits are taken through their choices and the listed gazebo choice through the list."""
        output = StringIO()
        call_command("playthrough_harness", self.story.pk, runs=4, steps=60, seed=1, stdout=output)
        self.assertIn("Endings reached: 4.", output.getvalue())

    def test_an_exit_is_passable_while_its_choice_is_offered(self):
        """The garden exit carries its choice's index; with the gate closed and the turn refreshed it is gone."""
        engine_state: dict = {}
        compiled = self.story.compiled_json
        state = InkRuntimeState(load_story_root(compiled), load_list_defs(compiled), engine_bindings=bindings_for(self.story, engine_state))
        state.continue_story()
        self.assertEqual([(exit_["to"], exit_["choice_index"]) for exit_ in passable_exits(self.story, engine_state, state)], [("garden", 1)])
        state.globals["gate_open"] = False
        state.refresh_choices()
        self.assertEqual(passable_exits(self.story, engine_state, state), [])
