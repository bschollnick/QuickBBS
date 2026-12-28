"""A map section in the web player's panel: drawn as one SVG from the section's data."""

from __future__ import annotations

import re
from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from ink_engine.game_panel import fill_map_sections, map_section

from interactive_fiction.tests.test_play_sections import render_ended_turn

_STREET = {"label": "Main Street", "color": "#ff0000", "path": "M0,0h50", "label_start": 5, "label_offset": 8, "dashed": False, "known": True}
_UNKNOWN_STREET = {"label": "", "color": "#b3b3b3", "path": "M0,10h50", "label_start": 5, "label_offset": 8, "dashed": True, "known": False}
_BUILDING = {
    "id": 45,
    "label": "Home",
    "image": "Images/house.jpg",
    "x": 10,
    "y": 20,
    "width": 30,
    "height": 20,
    "outlined": True,
    "anchors": [{"x": 25, "y": 0, "color": "#ff0000"}],
}


#: Resolves each image to its own path under /media/.
_ECHO_RESOLVER = SimpleNamespace(resolve=lambda requests: [f"/media/{path}" for _kind, path in requests])


def _render(here=None) -> str:
    section = map_section([_STREET, _UNKNOWN_STREET], [_BUILDING], viewbox="0 0 860 660", heading="Town Map", outside_paths=["M1,1h9"])
    section["here"] = here
    panel = fill_map_sections({"panel_sections": [section]}, media_resolver=_ECHO_RESOLVER)
    assert panel is not None
    return render_to_string("interactive_fiction/play_panel_section.jinja", {"section": panel["panel_sections"][0]}, using="Jinja2")


class MapPanelTests(SimpleTestCase):
    """The template draws what the section holds and nothing it does not."""

    def test_the_svg_has_the_view_box_and_the_heading(self):
        """The section's view box and heading are drawn."""
        html = _render()
        self.assertIn('viewBox="0 0 860 660"', html)
        self.assertIn("Town Map", html)

    def test_a_known_street_is_named_along_its_path_and_an_unknown_one_is_not(self):
        """Only the known street has a label."""
        html = _render()
        self.assertEqual(1, len(re.findall(r"<textPath", html)))
        self.assertIn("Main Street", html)

    def test_a_building_draws_its_picture_connector_and_outline(self):
        """One image from its resolved URL, one connector line and one outline."""
        html = _render()
        self.assertIn('href="/media/Images/house.jpg"', html)
        self.assertEqual(1, html.count("if-map-connector"))
        self.assertEqual(1, html.count("if-map-outline"))

    def test_the_marker_is_drawn_only_when_the_player_has_a_place(self):
        """No marker without `here`; one circle with it."""
        self.assertNotIn("if-map-here", _render())
        self.assertEqual(1, _render(here={"x": 5, "y": 6, "label": "You are here"}).count('class="if-map-here"'))


def _story_section():
    section = map_section([_STREET], [_BUILDING], viewbox="0 0 860 660", heading="Town Map")
    return fill_map_sections({"panel_sections": [section]}, media_resolver=_ECHO_RESOLVER)["panel_sections"][0]  # type: ignore[index]


class MapRegionTests(SimpleTestCase):
    """A story-region map is drawn in the story window, beside the choices, and not in the side panel."""

    def test_the_story_window_draws_the_map_beside_the_choices(self):
        """The map and the choices share the two-column wrapper."""
        context = {
            "sections": [],
            "transcript": [],
            "done": False,
            "choices": [{"index": 0, "text": "Close the map", "image_urls": []}],
            "story": SimpleNamespace(slug="game"),
            "turn_count": 1,
            "csrf_token": "t",
            "request": SimpleNamespace(htmx=False),
            "panel_slots": [_story_section()],
        }
        html = render_to_string("interactive_fiction/play_content.jinja", context, using="Jinja2")
        self.assertIn("if-story-with-map", html)
        self.assertLess(html.index("Close the map"), html.index("if-story-map"))
        self.assertIn("<svg", html)

    def test_the_story_window_has_no_wrapper_without_a_map(self):
        """A turn with no story-region section draws no map column."""
        self.assertNotIn("if-story-with-map", render_ended_turn([]))

    def test_the_side_panel_leaves_the_story_region_map_out(self):
        """A slot whose region is story is not drawn by the panel template."""
        context = {"story": SimpleNamespace(slug="game"), "turn_count": 1, "panel_sections": [], "panel_slots": [_story_section()]}
        html = render_to_string("interactive_fiction/play_panel.jinja", context, using="Jinja2")
        self.assertNotIn("<svg", html)


class MapClickTests(SimpleTestCase):
    """A street or building with a command posts it when clicked; one without is not clickable; a hexagram is drawn where asked."""

    @staticmethod
    def _html(**item_fields) -> str:
        building = {**_BUILDING, **item_fields.get("building", {})}
        street = {**_STREET, **item_fields.get("street", {})}
        section = map_section([street], [building], viewbox="0 0 860 660", heading="Town Map")
        section["hexagram_image"] = "UI/symbol.png"
        panel = fill_map_sections({"panel_sections": [section]}, media_resolver=_ECHO_RESOLVER)
        assert panel is not None
        context = {"section": panel["panel_sections"][0], "story": SimpleNamespace(slug="game"), "turn_count": 7, "csrf_token": "t"}
        return render_to_string("interactive_fiction/play_panel_section.jinja", context, using="Jinja2")

    def test_an_item_without_a_command_is_not_clickable(self):
        """No hx-post is drawn."""
        self.assertNotIn("hx-post", self._html())

    def test_a_building_with_a_command_posts_it_with_the_turn_count(self):
        """The building's group posts to the panel-command URL."""
        html = self._html(building={"command": {"id": "quick_walk", "item": "home"}})
        self.assertIn('hx-post="/if/game/panel-command/quick_walk/home/"', html)
        self.assertIn('"turn_count": 7', html)

    def test_a_street_name_with_a_command_posts_it(self):
        """The street's name text posts."""
        html = self._html(street={"command": {"id": "teleport_place", "item": "44"}})
        self.assertIn('hx-post="/if/game/panel-command/teleport_place/44/"', html)

    def test_a_hexagram_is_drawn_at_its_position_from_the_resolved_image(self):
        """One hexagram image at the given place, none for an item without one."""
        self.assertNotIn("if-map-hexagram", self._html())
        html = self._html(building={"hexagram": {"x": 3, "y": 4, "size": 18}})
        self.assertIn('class="if-map-hexagram" href="/media/UI/symbol.png" x="3" y="4" width="18" height="18"', html)


class StoryListTests(SimpleTestCase):
    """A story-region list sits in the choices column, left of the map."""

    def test_a_story_region_list_is_drawn_before_the_map(self):
        """The list's row comes before the map's SVG and inside the choices column."""
        listing = {"heading": "Teleport to", "region": "story", "rows": [{"label": "Your bedroom", "actions": []}]}
        context = {
            "sections": [],
            "transcript": [],
            "done": False,
            "choices": [{"index": 0, "text": "Cancel the spell", "image_urls": []}],
            "story": SimpleNamespace(slug="game"),
            "turn_count": 1,
            "csrf_token": "t",
            "request": SimpleNamespace(htmx=False),
            "panel_slots": [listing, _story_section()],
        }
        html = render_to_string("interactive_fiction/play_content.jinja", context, using="Jinja2")
        self.assertLess(html.index("Your bedroom"), html.index("<svg"))
        self.assertLess(html.index("Cancel the spell"), html.index("Your bedroom"))
        self.assertLess(html.index("Your bedroom"), html.index('class="if-story-map"'))
