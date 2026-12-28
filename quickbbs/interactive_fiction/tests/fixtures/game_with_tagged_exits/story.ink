VAR current_location = "hall"
VAR gate_open = true

-> hall

=== hall ===
~ current_location = "hall"
You are in the hall.
+ [Wait] -> hall
+ {gate_open} [Go to the garden # exit: garden] -> garden

=== garden ===
~ current_location = "garden"
You are in the garden.
+ [Go back # exit: hall] -> hall
+ [Go to the gazebo at the far end of the lawn # exit: gazebo] -> gazebo

=== gazebo ===
~ current_location = "gazebo"
You are in the gazebo.
-> END
