// A turn asking one form question (`# option:`): the choice after it reads the answer.
VAR difficulty = "Normal"
VAR money = 0
-> settings

=== settings ===
Pick a difficulty.
Easy # option: difficulty "Easy"
Normal # option: difficulty "Normal" checked
+ [Continue]
    { difficulty == "Easy":
        ~ money = money + 500
    }
    Money {money}, difficulty {difficulty}.
    -> DONE
