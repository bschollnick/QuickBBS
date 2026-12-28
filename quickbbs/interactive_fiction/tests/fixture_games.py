"""Fixture games under `tests/fixtures/`, installed into a test's albums root and played as trusted stories."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from django.contrib.auth import get_user_model
from django.test import Client
from django.utils.text import slugify

from interactive_fiction.engine_api import clear_api_descriptor_cache
from interactive_fiction.models import CurrentGame, EngineAPI, Story
from quickbbs.tests.albums_root import AlbumsRootTestCase

if TYPE_CHECKING:
    from django.contrib.auth.models import _User

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass(frozen=True)
class FixtureGame:
    """One fixture game folder and the names it is imported and enabled under."""

    folder: Path
    package: str
    submodules: tuple[str, ...]
    plugin: str = ""

    @property
    def module_names(self) -> tuple[str, ...]:
        """The package and its submodules as dotted names."""
        return (self.package, *(f"{self.package}.{name}" for name in self.submodules))


def _forget_modules(game: FixtureGame) -> None:
    """Drop the game's modules, so the next import loads the test's own copy."""
    for name in game.module_names:
        sys.modules.pop(name, None)


def prepare_fixture_game(testcase: AlbumsRootTestCase, game: FixtureGame) -> Path:
    """Clear the game's imports and the descriptor cache for `testcase`, and enable its plugin.

    Args:
        testcase: The running test; its cleanups clear the imports and the cache again.
        game: The fixture game.

    Returns:
        The game's folder path under the test's albums root, not yet created.
    """
    _forget_modules(game)
    testcase.addCleanup(_forget_modules, game)
    clear_api_descriptor_cache()
    testcase.addCleanup(clear_api_descriptor_cache)
    if game.plugin:
        EngineAPI.objects.update_or_create(
            name=game.plugin, defaults={"display_name": game.plugin.replace("_", " ").capitalize(), "is_enabled": True}
        )
    return Path(testcase.albums_dir) / "interactive_fiction" / game.package


def install_fixture_game(testcase: AlbumsRootTestCase, game: FixtureGame) -> Path:
    """Run `prepare_fixture_game()` and copy the game into the test's albums root.

    Args:
        testcase: The running test.
        game: The fixture game.

    Returns:
        The copied game folder.
    """
    game_dir = prepare_fixture_game(testcase, game)
    shutil.copytree(game.folder, game_dir, ignore=shutil.ignore_patterns("__pycache__"))
    return game_dir


def create_trusted_story(game: FixtureGame, *, owner: _User, title: str, source: Path, is_public: bool = False) -> Story:
    """Create the trusted `Story` row for a fixture game.

    Args:
        game: The fixture game; its `story.inkj` is the compiled story.
        owner: The story's owner.
        title: The story's title; the slug is made from it.
        source: The installed `story.inkj` or bundle the row points at.
        is_public: Whether every signed-in user may play it.

    Returns:
        The saved story, requiring the game's plugin when it has one.
    """
    return Story.objects.create(
        owner=owner,
        title=title,
        slug=slugify(title),
        compiled_json=json.loads((game.folder / "story.inkj").read_text(encoding="utf-8-sig")),
        is_public=is_public,
        is_engine_trusted=True,
        game_required_plugins=[game.plugin] if game.plugin else [],
        source_fqfn=str(source.resolve()).lower(),
    )


class FixtureGamePageTestCase(AlbumsRootTestCase):
    """A signed-in player on the play page of an installed, public fixture game.

    A subclass sets `GAME`, `USERNAME` and `TITLE`. `setUp()` leaves
    `self.user`, `self.story`, `self.client` and `self.page`, the first
    play-page response.
    """

    GAME: ClassVar[FixtureGame]
    USERNAME: ClassVar[str]
    TITLE: ClassVar[str]

    def setUp(self):
        """Install the game, create its story and player, and open the play page."""
        super().setUp()
        game_dir = install_fixture_game(self, self.GAME)
        self.user = get_user_model().objects.create_user(username=self.USERNAME, password="pw")
        self.story = create_trusted_story(self.GAME, owner=self.user, title=self.TITLE, source=game_dir / "story.inkj", is_public=True)
        self.client = Client()
        self.client.force_login(self.user)
        self.page = self.client.get(f"/if/{self.story.slug}/", secure=True)

    def _turn_count(self) -> int:
        """The player's saved turn count."""
        return CurrentGame.objects.get(user=self.user, story=self.story).turn_count
