"""The fixture's map: a hall, a garden south of it, and a gazebo east of the garden."""

from __future__ import annotations

from ink_engine.engine_plugins.location_graph import LocationGraph, add_missing_return_exits

MAP = add_missing_return_exits(
    {
        "locations": {
            "hall": {"known_by_default": True, "exits": [{"to": "garden", "position": "s", "label": "the garden"}]},
            "garden": {"known_by_default": True, "exits": [{"to": "gazebo", "position": "e", "label": "the gazebo", "one_way": True}]},
            "gazebo": {"known_by_default": True},
        }
    }
)

FIXTURE_MAP = LocationGraph(config=MAP, name="fixture_map")
PLUGIN = FIXTURE_MAP.plugin()
