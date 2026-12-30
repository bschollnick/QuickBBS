"""The fixture's panel: a notes tab and a map tab, whose content follows the story's `lamp_on` global."""

from __future__ import annotations

from typing import Any


def panel_context(engine_state: dict[str, Any], globals_: dict[str, Any], bindings: dict[str, Any]) -> dict[str, Any]:
    """Return the panel; the story selects its `open_tab`."""
    del engine_state, bindings
    lamp = "The lamp is lit." if globals_["lamp_on"] else "The lamp is dark."
    by_tab = {"notes": [{"heading": "Notes", "rows": [{"label": lamp}]}], "charts": [{"heading": "Charts", "rows": [{"label": lamp}]}]}
    return {
        "panel_tabs": [{"id": "notes", "label": "Notes"}, {"id": "charts", "label": "Charts"}],
        "panel_active_tab": globals_["open_tab"],
        "panel_sections": by_tab[globals_["open_tab"]],
        "panel_sections_by_tab": by_tab,
    }


def panel_action(engine_state: dict[str, Any], bindings: dict[str, Any], globals_: dict[str, Any], action_id: str, target_id: str) -> str:
    """Answer whether the lamp is lit."""
    del engine_state, bindings, action_id, target_id
    return "Lit." if globals_["lamp_on"] else "Dark."
