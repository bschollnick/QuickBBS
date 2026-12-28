"""play_content.jinja draws a turn's sections: stacked cells, tables, and video cells."""

from __future__ import annotations

from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase


def _paragraph(text: str, class_name: str = "", portrait_url: str | None = None) -> dict[str, object]:
    """One paragraph of a text cell."""
    return {"text": text, "class": class_name, "portrait": None, "portrait_url": portrait_url}


def _text(text: str, span: int = 1) -> dict[str, object]:
    """A text cell of one plain paragraph per line that is not blank."""
    return {"kind": "text", "paragraphs": [_paragraph(line) for line in text.split("\n") if line.strip()], "span": span}


def _media(url: str | None, kind: str = "image") -> dict[str, object]:
    return {"kind": kind, "url": url, "span": 1}


def render_ended_turn(sections: list[dict[str, object]], transcript: list[dict[str, object]] | None = None) -> str:
    """Render the play content partial for one ended turn."""
    context = {
        "sections": sections,
        "transcript": transcript or [],
        "done": True,
        "choices": [],
        "story": None,
        "turn_count": 1,
        "request": SimpleNamespace(htmx=False),
    }
    return render_to_string("interactive_fiction/play_content.jinja", context, using="Jinja2")


def _stacked(*cells: dict[str, object]) -> dict[str, object]:
    """A stacked section of one cell per row."""
    return {"table": False, "columns": 1, "widths": [], "rows": [[cell] for cell in cells]}


class StackedTests(SimpleTestCase):
    """A stacked section draws its cells in story order."""

    def test_cells_are_drawn_in_story_order(self):
        """Cells are drawn in story order."""
        html = render_ended_turn([_stacked(_text("Before.\n"), _media("/a.jpg"), _text("After.\n"))])
        self.assertLess(html.index("Before."), html.index('src="/a.jpg"'))
        self.assertLess(html.index('src="/a.jpg"'), html.index("After."))
        self.assertNotIn("if-turn-table", html)

    def test_a_video_cell_is_a_video_element(self):
        """A video cell is a video element."""
        html = render_ended_turn([_stacked(_media("/v.mp4", kind="video"))])
        self.assertIn('<video class="if-story-image" src="/v.mp4" autoplay muted loop playsinline></video>', html)
        self.assertNotIn('<img class="if-story-image" src="/v.mp4"', html)


class TableTests(SimpleTestCase):
    """A table draws each row as a grid of the section's columns."""

    def test_each_row_is_drawn_with_the_sections_widths(self):
        """Each row is drawn with the sections widths."""
        rows = [[_media("/h1.jpg"), _text("House one.\n")], [_media("/h2.jpg"), _text("House two.\n")]]
        html = render_ended_turn([{"table": True, "columns": 2, "widths": ["20%", "80%"], "rows": rows}])
        self.assertIn('style="--if-columns: 20% 80%"', html)
        self.assertEqual(html.count('class="if-turn-row"'), 2)
        self.assertEqual(html.count('class="if-turn-cell"'), 4)

    def test_equal_columns_and_a_span(self):
        """Equal columns and a span."""
        html = render_ended_turn([{"table": True, "columns": 3, "widths": [], "rows": [[_text("Wide.", span=2), _media("/a.jpg")]]}])
        self.assertIn("--if-columns: repeat(3, minmax(0, 1fr))", html)
        self.assertIn('style="--if-span: 2"', html)

    def test_an_unresolved_picture_leaves_an_empty_cell(self):
        """An unresolved picture leaves an empty cell."""
        html = render_ended_turn([{"table": True, "columns": 2, "widths": [], "rows": [[_media(None), _text("House.\n")]]}])
        self.assertEqual(html.count('class="if-turn-cell"'), 2)
        self.assertNotIn("<img", html)


class LineTests(SimpleTestCase):
    """A paragraph is drawn with its line's class and portrait."""

    def test_a_classed_line_with_a_portrait(self):
        """The class is `line-<class>` on the paragraph, and the portrait is first inside it."""
        cell = {"kind": "text", "paragraphs": [_paragraph("Hi.", "sophie", "/sophie.jpg"), _paragraph("Plain.")], "span": 1}
        html = render_ended_turn([_stacked(cell)])
        self.assertIn('<p class="line-sophie"><img class="turn-portrait" src="/sophie.jpg" alt="">Hi.</p>', html)
        self.assertIn("<p>Plain.</p>", html)

    def test_a_portrait_url_is_escaped(self):
        """A portrait URL is written escaped."""
        cell = {"kind": "text", "paragraphs": [_paragraph("Hi.", portrait_url='/a.jpg" onerror="x')], "span": 1}
        self.assertNotIn('onerror="x"', render_ended_turn([_stacked(cell)]))


class TranscriptTests(SimpleTestCase):
    """Each earlier turn is drawn as it was shown."""

    def test_an_earlier_turn_is_drawn_with_its_pictures(self):
        """An earlier turn is drawn with its pictures."""
        earlier = {"text": "Old.\n", "chosen_label": "Go", "sections": [_stacked(_media("/old.jpg"), _text("Old.\n"))]}
        current = {"text": "New.\n", "chosen_label": None, "sections": []}
        html = render_ended_turn([_stacked(_text("New.\n"))], transcript=[earlier, current])
        self.assertLess(html.index('src="/old.jpg"'), html.index("Old."))
        self.assertLess(html.index("Old."), html.index("New."))
