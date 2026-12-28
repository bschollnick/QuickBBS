"""A turn's form question (`# option:`): drawn as radio buttons of the choices form, answered with the choice.

Fixture: story_turn_form.ink asks for a difficulty, "Normal" checked; its
Continue choice prints the money the answer gives and the difficulty.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from interactive_fiction.models import CurrentGame, Story

FIXTURES = Path(__file__).parent / "fixtures"


class TurnFormTests(TestCase):
    """The form question's radio buttons and the answer they send."""

    def setUp(self):
        """Open the story at its form turn."""
        self.user = get_user_model().objects.create_user(username="former", password="pw")
        compiled = json.loads((FIXTURES / "story_turn_form.ink.json").read_text(encoding="utf-8-sig"))
        self.story = Story.objects.create(owner=self.user, title="Turn form", slug="turn-form", compiled_json=compiled, is_public=True)
        self.client = Client()
        self.client.force_login(self.user)
        self.page = self.client.get(f"/if/{self.story.slug}/", secure=True)

    def _continue(self, answers: dict[str, str]) -> bytes:
        """Take the Continue choice with these answers; return the partial."""
        turn_count = CurrentGame.objects.get(user=self.user, story=self.story).turn_count
        data = {"choice": 0, "turn_count": turn_count, **answers}
        return self.client.post(f"/if/{self.story.slug}/play/", data, secure=True, HTTP_HX_REQUEST="true").content

    def test_each_option_is_a_radio_button_of_the_choices_form(self):
        """An option line is a radio button named after its variable, sent by the choices form, the checked one checked."""
        content = self.page.content.decode()
        self.assertIn('<form id="if-choices-form"', content)
        self.assertIn('<input type="radio" form="if-choices-form" name="difficulty" value="&#34;Easy&#34;"> Easy', content)
        self.assertIn('<input type="radio" form="if-choices-form" name="difficulty" value="&#34;Normal&#34;" checked> Normal', content)

    def test_the_answer_is_set_before_the_choice(self):
        """The choice reads the answer sent with it."""
        self.assertIn(b"Money 500, difficulty Easy.", self._continue({"difficulty": '"Easy"'}))

    def test_no_answer_takes_the_checked_option(self):
        """A choice sent without an answer takes the checked option."""
        self.assertIn(b"Money 0, difficulty Normal.", self._continue({}))

    def test_the_past_turn_draws_its_options_as_text(self):
        """Once answered, the form turn shows in the transcript without radio buttons."""
        self.assertNotIn(b'type="radio"', self._continue({"difficulty": '"Easy"'}))
