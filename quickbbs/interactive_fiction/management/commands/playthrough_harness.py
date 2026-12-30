"""Random-playthrough regression harness for a live, trusted story.

Drives a real Story through random choices, using the exact same
production path a real player's turn does (`load_list_defs` +
`bindings_for(story, engine_state)`, per `views.py`'s own play view) --
never a hand-assembled binding list, which previously produced a false
"hundreds of call sites answer nobody-is-anywhere" scare: that scare's
real cause was a test harness that omitted the generic
`character_occupancy` plugin from its own hand-built descriptor list,
not a corpus or engine defect.

Each step picks a story choice (one the play page lists beside the
compass, `choices_beside_panel()`) or an exit the compass offers as
passable (`passable_exits()`, looked up as `panel_views.play_take_exit`
does), each kind with equal chance while both are offered, then one of
that kind at random. An exit is taken with `take_panel_exit()`.

A "dead end" here means: a turn offers no choice and no exit and the
story is not `done` (`DONE`/`END` reached) -- the pointer ran off the end
of content with nothing to do next, which for a real player is a stuck
game. A turn that offers nothing once the story is `done` (an ending)
ends that one run cleanly and is not counted as a dead end.

Usage:
    python manage.py playthrough_harness <story_pk> [--runs N] [--steps N]
"""

from __future__ import annotations

import random
from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from ink_engine.engine import Container, InkRuntimeState, load_list_defs, load_story_root
from ink_engine.game_panel import choices_beside_panel, compass_sections, fill_exit_choices, fill_exit_conditions
from ink_engine.travel import take_panel_exit

from interactive_fiction.engine_services import bindings_for, game_panel_context
from interactive_fiction.models import Story


def passable_exits(story: Story, engine_state: dict[str, Any], state: InkRuntimeState) -> list[dict[str, Any]]:
    """Return the exits the play page's compass offers as passable on this turn.

    Args:
        story: The story being played.
        engine_state: The session's plugin state.
        state: The session's story state, for the exits' condition functions.

    Returns:
        The passable exits of every compass section, in panel order.
    """
    return _passable(_turn_panel(story, engine_state, state))


def _turn_panel(story: Story, engine_state: dict[str, Any], state: InkRuntimeState) -> dict[str, Any] | None:
    """Return the panel context the play page draws for this turn, with its exits filled."""
    return fill_exit_choices(fill_exit_conditions(game_panel_context(story, engine_state, state.globals), state), state)


def _passable(panel: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return the passable exits of a panel's compass sections, in panel order."""
    return [exit_ for section in compass_sections(panel) for exit_ in section.get("exits", []) if exit_.get("passable")]


#: How one playthrough stopped.
ENDING = "ending"
DEAD_END = "dead end"
CAPPED = "capped"
EXCEPTION = "exception"


def play_one_run(story: Story, root: Container, list_defs: dict[str, dict[str, int]], max_steps: int) -> tuple[str, int, str]:
    """Play one random playthrough of `story`.

    Args:
        story: The story to play, with a new session.
        root: Its compiled story, from `load_story_root()`.
        list_defs: Its list definitions, from `load_list_defs()`.
        max_steps: The most steps to take.

    Returns:
        How it stopped (`ENDING`, `DEAD_END`, `CAPPED` or `EXCEPTION`),
        the steps taken, and the exception's repr, or "".
    """
    engine_state: dict[str, Any] = {}
    state = InkRuntimeState(root, list_defs, engine_bindings=bindings_for(story, engine_state))
    step = 0
    try:
        state.continue_story()
        for step in range(1, max_steps + 1):
            panel = _turn_panel(story, engine_state, state)
            offered = [{"index": index, "text": choice.text} for index, choice in enumerate(state.current_choices)]
            choices = [choice["index"] for choice in choices_beside_panel(offered, panel)]
            exits = _passable(panel)
            if not choices and not exits:
                return (ENDING if state.done else DEAD_END), step, ""
            # A story choice and an exit are equally likely, however many exits the place has.
            if choices and (not exits or random.random() < 0.5):
                state.choose(random.choice(choices))
                state.continue_story()
            else:
                exit_ = random.choice(exits)
                take_panel_exit(state, exit_)
    except Exception as exc:  # noqa: BLE001 - a real crash mid-playthrough is exactly what this harness exists to surface
        return EXCEPTION, step, repr(exc)
    return CAPPED, max_steps, ""


class Command(BaseCommand):
    """`playthrough_harness <story_pk>`: random playthroughs of one story, failing on a dead end or an exception."""

    help = "Drive a trusted story through random playthroughs, reporting hangs and dead ends."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("story_pk", type=int, help="Primary key of the Story to drive.")
        parser.add_argument("--runs", type=int, default=40, help="Number of independent playthroughs (default 40).")
        parser.add_argument("--steps", type=int, default=600, help="Max steps per playthrough (default 600).")
        parser.add_argument("--seed", type=int, default=None, help="Random seed, for a reproducible run.")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            story = Story.objects.get(pk=options["story_pk"])
        except Story.DoesNotExist as exc:
            raise CommandError(f"No Story with pk={options['story_pk']}") from exc

        runs, max_steps = options["runs"], options["steps"]
        if options["seed"] is not None:
            random.seed(options["seed"])

        # `max_steps` is a safety bound, not a pass/fail signal on its own:
        # a long story may not converge on DONE/END within 600 random steps:
        # a baseline run averaged ~562 steps/run, so most runs use nearly
        # the full budget without reaching an ending. The failures this
        # loop watches for are a dead end and an uncaught exception.
        loaded_story = (load_story_root(story.compiled_json), load_list_defs(story.compiled_json))
        outcomes: Counter[str] = Counter()
        total_steps = 0
        errors: list[str] = []
        for run_index in range(runs):
            outcome, steps, detail = play_one_run(story, *loaded_story, max_steps)
            outcomes[outcome] += 1
            total_steps += steps
            if outcome == DEAD_END:
                errors.append(f"run {run_index}: dead end at step {steps}")
            elif outcome == EXCEPTION:
                errors.append(f"run {run_index}: exception at step {steps}: {detail}")

        self.stdout.write(f"{runs} runs x up to {max_steps} steps, {total_steps} total steps.")
        self.stdout.write(
            f"Endings reached: {outcomes[ENDING]}. "
            f"Hit the step cap (not a failure on its own): {outcomes[CAPPED]}. "
            f"Dead ends: {outcomes[DEAD_END]}. Exceptions: {outcomes[EXCEPTION]}."
        )
        if errors:
            self.stdout.write("\n".join(["Details:", *(f"  {error}" for error in errors)]))
        if outcomes[DEAD_END] or outcomes[EXCEPTION]:
            raise CommandError("Playthrough harness found real issues -- see output above.")
        self.stdout.write(self.style.SUCCESS("Clean: 0 dead ends, 0 exceptions."))
