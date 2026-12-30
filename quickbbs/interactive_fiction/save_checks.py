"""The check that an uploaded save can be played before it is stored."""

from __future__ import annotations

import copy
import json
import logging
from typing import Any

from django.core.handlers.wsgi import WSGIRequest
from if_session.session_state import MAX_UNDO_TURNS, SaveFormatError, undo_target
from ink_engine.engine import InkPathError, StoryRuntimeError

from interactive_fiction.models import Story
from interactive_fiction.views import _load_game_state, _play_content_context

logger = logging.getLogger(__name__)

#: The largest turn count the database's integer column holds.
_MAX_TURN_COUNT = 2**31 - 1

_DAMAGED = "This save file is damaged and cannot be read"

#: What reading a malformed state raises, whichever field is wrong.
_UNREADABLE_STATE_ERRORS = (ArithmeticError, AttributeError, InkPathError, LookupError, RecursionError, StoryRuntimeError, TypeError, ValueError)


def damaged_save_reason(request: WSGIRequest, story: Story, envelope: object) -> str:
    """Return why an uploaded save's game cannot be played, or "" when it can.

    Loads and draws the game in the file, and each earlier turn Undo can
    reach. An envelope that holds no state at all is left to
    `if_session.game_saves.import_game_save()`, which names the problem.

    Args:
        request: The upload request.
        story: The story the save is imported into.
        envelope: The decoded file.

    Returns:
        A message for the player, or "".
    """
    state = envelope.get("state") if isinstance(envelope, dict) else None
    # PostgreSQL cannot store a NUL character.
    if "\\u0000" in json.dumps(state):
        return _DAMAGED
    turns = 0
    while isinstance(state, dict) and turns <= MAX_UNDO_TURNS:
        try:
            if not _is_playable(request, story, state):
                return _DAMAGED
            state = undo_target(state)
        except SaveFormatError:
            return ""
        except _UNREADABLE_STATE_ERRORS as error:
            logger.info("interactive_fiction.save_checks: refused a save for story %r: %r", story, error)
            return _DAMAGED
        turns += 1
    return ""


def _is_playable(request: WSGIRequest, story: Story, state: dict[str, Any]) -> bool:
    """Return whether one saved turn has storable values and loads and draws; raise what a malformed field raises."""
    turn_count = state.get("turn_count", -1)
    if not isinstance(turn_count, int) or not -1 <= turn_count <= _MAX_TURN_COUNT or not isinstance(state.get("engine_state", {}), dict):
        return False
    # Copied: drawing the game may write to the plugin state it is given.
    trial = copy.deepcopy(state)
    _play_content_context(request, story, _load_game_state(story, trial, trial.get("engine_state", {})), trial)
    return True
