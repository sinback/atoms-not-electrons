## worklists/invalid/ directory

Invalid worklists live here and exist to test our worklist-parsing and robot-piloting code.

### Design rule: exactly one fault per fixture

Each fixture differs from a **valid** worklist in exactly one way. That way a negative test can assert the *specific* error it expects (error type and line number) and can't pass because the parser tripped over some unrelated problem first.

Fixtures are numbered (`0.txt`, `1.txt`, …) rather than named after their fault; this table is the source of truth for what each one breaks.

Fixtures 0–2 are built from this minimal valid worklist (1 robot, 1 SKU with capacity 10, 1 pallet, 1 single-item order):

```
1
5 5
1
10
1
10 10 0
1
0
```

| File | Derived from | The one fault | Expected parser behavior |
|------|--------------|---------------|--------------------------|
| `0.txt` | minimal worklist | Robot count is `0` (and the robot position line is removed to match). No robots means no solution can exist. | Error: no robots |
| `1.txt` | minimal worklist | Line 2: the robot starts at `(1000, 1000)`, outside the 60x40 grid. | Error: robot out of bounds, line 2 |
| `2.txt` | minimal worklist | Line 8: the order `0 1` references SKU `1`, but only SKU `0` is defined. | Error: unknown SKU in order, line 8 |
| `3.txt` | `../BIG_ORDER.txt` | Line 3: the second robot starts at `(25, 22)`, the same cell as the first robot. This breaks the Collision rule in `PROJECT_INSTRUCTIONS.md`. (It also ends with a trailing newline, which `BIG_ORDER.txt` lacks. That's not a fault; the parser should accept files with or without one.) | Error: overlapping entities, line 3 |
| `4.txt` | minimal worklist | Line 3: a blank line between the robot's position and the SKU count. Blank lines are allowed only before the first line and after the last. | Error: blank line, line 3 |

To check that a fixture still has exactly one fault, diff it against its source, e.g. `diff ../BIG_ORDER.txt 3.txt`.

### Adding fixtures

We'll add more invalid examples as we go to harden our order parser. Always consult with the user before adding a file here: they need to review any files here before they're checked in or you work with them. New fixtures take the next free number, follow the one-fault rule, and get a row in the table above.
