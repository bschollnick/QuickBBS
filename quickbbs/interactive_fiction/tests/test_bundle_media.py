"""Media tags resolved from a bundle, and the open-bundle cache.

Every assertion here is about the MECHANISM: a tag resolves literally
when a game ships no resolver, the game's own resolver is consulted when
it does, the `newgame:` namespace is this application's rather than the
game's, and an open bundle is cached and really closed on eviction.

The fixture is a synthetic game built by the real bundler
(`bundle_fixtures`). Whether one particular game's 1,591 tags all resolve
is a fact about that game's content and belongs with the game, not here.
"""

from __future__ import annotations

import io
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from ink_engine.bundler import build_bundle, select_bundle_contents
from ink_engine.media_resolver import ResolvedMedia
from PIL import Image

from interactive_fiction.bundle_media import (
    MAX_OPEN_BUNDLES,
    build_cover_thumbnail,
    bundle_source,
    close_all_bundles,
    cover_member,
    resolve_tag_in_bundle,
)
from interactive_fiction.images import DjangoMediaResolver
from interactive_fiction.models import Story
from interactive_fiction.tests.bundle_fixtures import (
    ABSENT_TAG,
    COMPILED_STORY,
    IMAGES,
    NEW_GAME_IMAGE,
    VIDEO_TAG,
    write_bundle,
    write_game_directory,
)


class BundleFixtureTestCase(SimpleTestCase):
    """One synthetic bundle per class, with no game-owned resolver."""

    with_resolver = False
    with_cover = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = Path(tempfile.mkdtemp())
        cls.bundle = write_bundle(
            cls.tmp,
            name="mediagame",
            with_resolver=cls.with_resolver,
            with_cover=cls.with_cover,
        )

    @classmethod
    def tearDownClass(cls):
        close_all_bundles()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.addCleanup(close_all_bundles)


class FoundFileKindTests(BundleFixtureTestCase):
    """`DjangoMediaResolver.resolve_each()` serves each tag by the kind of the bundle file found."""

    def test_the_file_found_decides_image_or_video(self):
        """A clip named by an image tag is served as a video, and a still named by a video tag as an image."""
        story = SimpleNamespace(bundle_path=self.bundle, slug="mediagame", is_engine_trusted=False)
        answers = DjangoMediaResolver(story).resolve_each([("image", VIDEO_TAG), ("video", "hero/portrait.jpg"), ("image", ABSENT_TAG)])
        self.assertEqual(
            answers,
            [
                ResolvedMedia("video", reverse("if_story_video", args=["mediagame", VIDEO_TAG])),
                ResolvedMedia("image", reverse("if_story_image", args=["mediagame", "hero/portrait.jpg"])),
                None,
            ],
        )


class LiteralTagTests(BundleFixtureTestCase):
    """A game shipping no resolver answers its tags literally."""

    def test_a_tag_naming_a_real_member_resolves_to_it(self):
        """A tag naming a real member resolves to it."""
        self.assertEqual(resolve_tag_in_bundle(self.bundle, "hero/portrait.jpg", is_engine_trusted=True), "hero/portrait.jpg")

    def test_a_tag_naming_nothing_answers_none(self):
        """A tag naming nothing answers None."""
        self.assertIsNone(resolve_tag_in_bundle(self.bundle, ABSENT_TAG, is_engine_trusted=True))

    def test_a_video_tag_resolves_the_same_way(self):
        """A video tag resolves the same way."""
        self.assertEqual(resolve_tag_in_bundle(self.bundle, VIDEO_TAG, is_engine_trusted=True), VIDEO_TAG)

    def test_every_shipped_image_resolves(self):
        """The corpus-wide claim, at fixture scale: nothing the game ships
        is unreachable through a tag."""
        for tag in ("hero/portrait.jpg", "hero/standing.jpg", "villain/portrait.jpg"):
            with self.subTest(tag=tag):
                self.assertIsNotNone(resolve_tag_in_bundle(self.bundle, tag, is_engine_trusted=True))


class ImageResolverTrustTests(TestCase):
    """A game's `image_resolver.py` runs only when its story is trusted."""

    def setUp(self):
        """Bundle a game whose `image_resolver.py` writes a file when it is imported."""
        self.addCleanup(close_all_bundles)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.ran = root / "image_resolver_ran"
        game_dir = write_game_directory(root / "trustgame", with_resolver=True)
        with (game_dir / "image_resolver.py").open("a", encoding="utf-8") as module:
            module.write(f"\nopen({str(self.ran)!r}, 'w').close()\n")
        bundle = build_bundle(select_bundle_contents(game_dir), root / "trustgame.zip")
        owner = get_user_model().objects.create_user(username="trust-owner", password="pw")
        self.story = Story.objects.create(
            owner=owner, title="Trust", slug="trust-game", compiled_json=COMPILED_STORY, is_public=True, source_fqfn=str(bundle)
        )

    def _serve(self, tag: str) -> bytes | None:
        """Return the bytes the image view sends for `tag`, or None for a 404."""
        self.client.force_login(self.story.owner)
        response = self.client.get(reverse("if_story_image", args=[self.story.slug, tag]), secure=True)
        return None if response.status_code == 404 else response.getvalue()

    def test_an_untrusted_game_runs_no_code_and_still_serves_path_tags(self):
        """The turn's URLs and the image view both use the path lookup alone."""
        requests = [("image", "hero/standing.jpg"), ("image", ABSENT_TAG)]
        url = reverse("if_story_image", args=[self.story.slug, "hero/standing.jpg"])
        self.assertEqual(DjangoMediaResolver(self.story).resolve(requests), [url])
        self.assertEqual(DjangoMediaResolver(self.story).resolve_each(requests), [ResolvedMedia("image", url), None])
        self.assertEqual(self._serve("hero/standing.jpg"), IMAGES["hero/standing.jpg"])
        self.assertIsNone(self._serve(ABSENT_TAG))
        self.assertFalse(self.ran.exists())

    def test_a_trusted_game_answers_its_own_tags(self):
        """The fixture's resolver sends every `hero/*.jpg` to the portrait."""
        self.story.is_engine_trusted = True
        self.story.save(update_fields=["is_engine_trusted"])
        self.assertEqual(self._serve(ABSENT_TAG), IMAGES["hero/portrait.jpg"])
        self.assertTrue(self.ran.exists())

    def test_removing_trust_stops_a_resolver_already_loaded(self):
        """The module stays in memory, and an untrusted story no longer reaches it."""
        self.story.is_engine_trusted = True
        self.assertEqual(len(DjangoMediaResolver(self.story).resolve([("image", ABSENT_TAG)])), 1)
        self.story.is_engine_trusted = False
        self.assertEqual(DjangoMediaResolver(self.story).resolve([("image", ABSENT_TAG)]), [])


class GameResolverTests(BundleFixtureTestCase):
    """A game shipping a resolver has it consulted instead."""

    with_resolver = True

    def test_the_games_own_rules_rewrite_the_tag(self):
        """The fixture's resolver sends any `hero/*.jpg` to the portrait,
        which a literal lookup would never do."""
        self.assertEqual(resolve_tag_in_bundle(self.bundle, "hero/standing.jpg", is_engine_trusted=True), "hero/portrait.jpg")

    def test_a_tag_the_resolver_declines_is_looked_up_as_a_path(self):
        """A game resolver's None leaves the tag to the path lookup."""
        declining = SimpleNamespace(resolve_tag=lambda **_arguments: None)
        with mock.patch("interactive_fiction.bundle_media._game_resolver", return_value=declining):
            self.assertEqual(resolve_tag_in_bundle(self.bundle, "villain/portrait.jpg", is_engine_trusted=True), "villain/portrait.jpg")
            self.assertEqual(resolve_tag_in_bundle(self.bundle, "villain/portrait", is_engine_trusted=True), "villain/portrait.jpg")
            self.assertIsNone(resolve_tag_in_bundle(self.bundle, ABSENT_TAG, is_engine_trusted=True))

    def test_a_tag_the_resolver_passes_through_still_resolves(self):
        """A tag the game's resolver passes through still resolves."""
        self.assertEqual(resolve_tag_in_bundle(self.bundle, "villain/portrait.jpg", is_engine_trusted=True), "villain/portrait.jpg")

    def test_a_resolver_answering_nothing_answers_none(self):
        """A resolver answering nothing answers None."""
        self.assertIsNone(resolve_tag_in_bundle(self.bundle, "nobody/nothing.jpg", is_engine_trusted=True))


class OpenBundleCacheTests(BundleFixtureTestCase):
    """Open bundles are cached, and an evicted one is closed."""

    def test_the_same_bundle_is_opened_once(self):
        """Opening parses the central directory; a lookup once open is
        orders of magnitude cheaper, so the open source is cached."""
        self.assertIs(bundle_source(self.bundle), bundle_source(self.bundle))

    def test_a_missing_bundle_answers_none_rather_than_raising(self):
        """A missing bundle answers None rather than raising."""
        self.assertIsNone(bundle_source(self.tmp / "no_such_bundle.zip"))

    def test_a_bundle_rebuilt_in_place_is_reopened(self):
        """A rebuild at the same path is read anew, and the old archive is closed."""
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        bundle = write_bundle(root, name="rebuilt")
        old = bundle_source(bundle)
        self.assertIsNone(cover_member(bundle))
        write_bundle(root, name="rebuilt", with_cover=True)
        self.assertIsNotNone(cover_member(bundle))
        self.assertIsNot(bundle_source(bundle), old)
        with self.assertRaises(ValueError):
            old.read_bytes("manifest.yaml")

    def test_eviction_closes_the_archive_it_drops(self):
        """A plain LRU would drop the reference and leak the descriptor."""
        source = bundle_source(self.bundle)
        for index in range(MAX_OPEN_BUNDLES + 1):
            bundle_source(self.tmp / f"filler{index}.zip")  # each answers None, the real one stays
        close_all_bundles()
        with self.assertRaises(ValueError):
            source.read_bytes("manifest.yaml")


class NewGameImageTests(BundleFixtureTestCase):
    """Character-creation images are this application's own namespace.

    A game's shipped resolver answers STORY tags; it knows nothing about
    `newgame:`. Before this was handled, every character-creation picture
    on a bundled game 404'd.
    """

    with_resolver = True

    def test_each_declared_option_image_resolves(self):
        """Each declared new-game option image resolves."""
        self.assertIsNotNone(resolve_tag_in_bundle(self.bundle, f"newgame:{NEW_GAME_IMAGE}", is_engine_trusted=True))

    def test_it_finds_them_where_the_bundler_put_them(self):
        """A game FOLDER keeps these at its root; the bundler places them
        under `UI/`. Both layouts are searched rather than either being
        assumed."""
        self.assertEqual(resolve_tag_in_bundle(self.bundle, f"newgame:{NEW_GAME_IMAGE}", is_engine_trusted=True), f"UI/{NEW_GAME_IMAGE}")

    def test_an_undeclared_image_is_not_invented(self):
        """An undeclared new-game image answers None."""
        self.assertIsNone(resolve_tag_in_bundle(self.bundle, "newgame:no_such_option.png", is_engine_trusted=True))

    def test_the_namespace_does_not_leak_into_story_tags(self):
        """A story tag merely STARTING like the prefix must still go to
        the game's own resolver, not the UI search."""
        self.assertIsNone(resolve_tag_in_bundle(self.bundle, "newgame_but_not_the_prefix.png", is_engine_trusted=True))


class CoverImageTests(BundleFixtureTestCase):
    """A game's cover image, found in its bundle."""

    def test_a_game_shipping_no_cover_answers_none(self):
        """A missing cover is cosmetic, not an error."""
        self.assertIsNone(cover_member(self.bundle))

    def test_a_missing_bundle_answers_none(self):
        """A missing bundle has no cover."""
        self.assertIsNone(cover_member(self.tmp / "no_such_bundle.zip"))


class CoverThumbnailTests(TestCase):
    """A bundle's cover is thumbnailed into a `ThumbnailFiles` row."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(close_all_bundles)

    def test_a_real_cover_gives_all_three_thumbnails(self):
        """A real cover gives all three thumbnails."""
        game_dir = write_game_directory(self.tmp / "covergame", with_cover=True)
        buffer = io.BytesIO()
        Image.new("RGB", (300, 200), "blue").save(buffer, format="JPEG")
        (game_dir / "cover.jpg").write_bytes(buffer.getvalue())
        bundle = build_bundle(select_bundle_contents(game_dir), self.tmp / "covergame.zip")

        row = build_cover_thumbnail(bundle)

        self.assertIsNotNone(row)
        for thumb in (row.small_thumb, row.medium_thumb, row.large_thumb):
            self.assertEqual(bytes(thumb[:3]), b"\xff\xd8\xff")
