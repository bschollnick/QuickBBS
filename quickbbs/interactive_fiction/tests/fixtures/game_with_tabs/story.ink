VAR lamp_on = false
VAR open_tab = "notes"

-> room

=== room ===
You are in a room.
+ [Wait] -> room
+ [Unroll the chart]
    ~ open_tab = "charts"
    -> room
