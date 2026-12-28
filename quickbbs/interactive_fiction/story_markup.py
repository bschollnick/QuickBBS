"""Render the small set of inline HTML tags story text is allowed to use.

A converted game's original source may write its prose as HTML, leaning on `<i>`/`<b>`
for real narrative work — the opening screen bolds `extra-credit
assignment` and `History Classroom` precisely because those are the
player's instructions, and italicises `Sacred Book of Control` as the
title of the thing the whole game is about. The Ink conversion carried
that markup across verbatim.

Ink itself has no concept of markup: `inklecate` passes `<i>` through as
four ordinary characters, and the engine hands the string to the view
unchanged. Whether the player sees italics or a literal `<i>` is decided
solely by the template — and `quickbbs/settings.py` sets
`"autoescape": True`, so `<` was being rendered as `&lt;` and every tag
showed up as visible text. Nothing stripped the markup; the escaper
neutralised it.

The fix is NOT `|safe`. Story text comes from `.inkj` files in the
Albums tree, which is untrusted content — marking it safe wholesale would
let any future story emit `<script>` into a logged-in player's page.
Instead this module escapes everything, then re-enables exactly the tags
on `ALLOWED_TAGS`. A tag outside that set stays escaped and visibly
literal, which is the honest failure mode: the author sees their tag
didn't render, rather than the tag silently executing.
"""

from __future__ import annotations

import html
import re

from markupsafe import Markup

# Inline emphasis and the line break. Deliberately no `<img>`, `<a>`, or anything
# carrying attributes: attributes are where `onerror=`/`javascript:`
# payloads live, and images belong to the `# image:` tag pipeline
# (interactive_fiction.bundle_media), which resolves them against the
# game's own bundle instead of letting story text address arbitrary URLs.
ALLOWED_TAGS: frozenset[str] = frozenset({"i", "b", "em", "strong", "br"})

# Allowed tags with no content; story text writes them `<br>`, `<br/>` or `<br />`.
VOID_TAGS: frozenset[str] = frozenset({"br"})

# Matches an escaped tag with NO attributes, e.g. "&lt;i&gt;", "&lt;/b&gt;"
# or "&lt;br /&gt;". Attribute-bearing tags never match, so they stay escaped.
_ESCAPED_TAG_RE = re.compile(r"&lt;(/?)([a-zA-Z][a-zA-Z0-9]*)( ?/)?&gt;")

# Matches an escaped `<style=name>` or `</style>`: the inline tag naming a
# prose style, which becomes `<span class="style-name">` so a game's own
# stylesheet can define it. The name is letters, digits, "-" and "_" only.
_ESCAPED_STYLE_RE = re.compile(r"&lt;(?:style=([A-Za-z0-9_-]+)|(/)style)&gt;")


# Matches an escaped `<link=id>words</link>`: words that take the turn's
# choice tagged `# link: id` (`ink_engine.turn_tags.link_id()`). They become
# `<span class="if-inline-choice" data-link="id">`; the play page makes the
# span take the choice when the turn offers it, and leaves it as text when not.
_ESCAPED_LINK_RE = re.compile(r"&lt;link=([A-Za-z0-9_-]+)&gt;(.*?)&lt;/link&gt;")


def _link_spans(escaped: str) -> str:
    """Return escaped text with each link run as an `if-inline-choice` span; an unmatched link tag stays escaped."""
    return _ESCAPED_LINK_RE.sub(r'<span class="if-inline-choice" data-link="\1">\2</span>', escaped)


def _style_spans(escaped: str) -> str:
    """Return escaped text with its style tags as spans; an unmatched close stays escaped, an open one closes at the end."""
    parts: list[str] = []
    depth = 0
    position = 0
    for match in _ESCAPED_STYLE_RE.finditer(escaped):
        parts.append(escaped[position : match.start()])
        position = match.end()
        if match.group(1):
            depth += 1
            parts.append(f'<span class="style-{match.group(1)}">')
        elif depth:
            depth -= 1
            parts.append("</span>")
        else:
            parts.append(match.group(0))
    parts.append(escaped[position:])
    return "".join(parts) + "</span>" * depth


def _unescape_allowed(match: re.Match[str]) -> str:
    """Restore one escaped tag to real markup when it is on the allowlist.

    Args:
        match: A match of `_ESCAPED_TAG_RE`, group 1 being "/" for a
            closing tag, group 2 the tag name and group 3 the slash of a
            self-closing tag.

    Returns:
        The real tag (e.g. `<i>`, `<br>`) when allowed, otherwise the
        matched text unchanged so it stays escaped and renders literally.
        A void tag is allowed only as an opening tag, and a self-closing
        slash only on a void tag.
    """
    closing, name, self_closing = match.group(1), match.group(2).lower(), match.group(3)
    if name not in ALLOWED_TAGS:
        return match.group(0)
    if name in VOID_TAGS:
        return match.group(0) if closing else f"<{name}>"
    if self_closing:
        return match.group(0)
    return f"<{closing}{name}>"


def story_html(text: str | None) -> Markup:
    """Escape story text, then re-enable the allowed inline emphasis tags and style tags.

    Escape-then-selectively-unescape (rather than strip-the-bad-tags) is
    the safe direction: anything this function does not explicitly permit
    has already been neutralised by the time it is considered, so a tag
    shape nobody anticipated fails closed.

    Args:
        text: One paragraph of story text as the Ink engine produced it,
            possibly containing `<i>`/`<b>`. None/empty is tolerated so
            callers need no guard.

    Returns:
        Markup safe to render, with allowlisted tags live, each
        `<style=name>` run a `<span class="style-name">`, each
        `<link=id>` run a `<span class="if-inline-choice" data-link="id">`,
        and everything else escaped.
    """
    if not text:
        return Markup("")
    return Markup(_link_spans(_style_spans(_ESCAPED_TAG_RE.sub(_unescape_allowed, html.escape(str(text))))))
