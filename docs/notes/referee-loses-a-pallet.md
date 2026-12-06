# The referee can lose track of a dragged pallet

**For sinback, to raise with Tutor Intelligence once we are under 35,000.** Not a request to
change the live grader: a thing we noticed, can reproduce in six lines, and had to design round.

## In one sentence

If one robot drags a pallet into a cell in the same timestep that another robot drags a pallet
out of it, the referee accepts both moves, and then, if the arriving robot's move is listed first,
forgets that the arriving pallet is there: its next `undock` (or anyone's `pick` or `dock` on
it) is rejected with "no pallet at ... target".

## Reproduce it

Two robots, two pallets, six actions. Robot 1 drags its pallet through (10,5); robot 0 drags
its pallet into (10,5) as robot 1's leaves.

```bash
node vendor/ti-testbench/cli.mjs docs/notes/referee-loses-a-pallet/arrives-first_solution.txt \
     docs/notes/referee-loses-a-pallet/arrives-first_worklist.txt
```

prints `"error": "timestep 3: error U: no pallet at undock target"`. Both engines agree (add
`--engine readable`).

```bash
node vendor/ti-testbench/cli.mjs docs/notes/referee-loses-a-pallet/leaves-first_solution.txt \
     docs/notes/referee-loses-a-pallet/leaves-first_worklist.txt
```

is the same scene with the two robots' ids exchanged, so that the leaving robot acts first. It
prints `"error": null`. (Neither file fulfills the order; only the error matters.)
`tests/test_rings.py` runs both, so we will know if the vendored copy ever changes.

## Why

Summarising `applyAction` in `vendor/ti-testbench/testbench.mjs` (the readable port; read it
there, this is a paraphrase and not its text): the referee keeps a map from cell to pallet.
When a robot moves, each pallet docked to it is removed from the map at its old cell and added
at its new one. Moves in one timestep are applied one robot at a time, in the order the actions
appear in the solution file. (An earlier version of this note said "in order of robot id";
the files here list robots in id order, which hid the difference. `tests/test_sim_differential.py`
shows that swapping the two move lines, with the same ids, makes the error go away.)

```
approximate pseudocode
for each moving robot, in file order:
    for each pallet docked to it:
        map.delete(old cell)
        map.set(new cell, pallet)
```

So when the arriving robot goes first, it files its pallet under the shared cell, and then the
leaving robot deletes that cell's entry while moving its own pallet away. The arriving pallet
still has the right position; only the map has lost it. Every later lookup by cell (`undock`,
`dock`, `pick`, and the check that stops robots walking into pallets) no longer sees it.

Whether the two moves should be legal at all is the question we would ask. PROJECT_INSTRUCTIONS
says a move's target must be empty and that no two entities share a cell. The referee lets a
robot or pallet into a cell that a pallet is leaving in the same timestep, which is the same
generosity that makes robot "trains" work. Given that it does, the map should survive it.

## How this differs from the gaps we already list

`vendor/ti-testbench/README.md`, "Validator gaps", lists three things the referee accepts that
the written rules arguably forbid. This is the other way round: something the referee itself
allows and then can't follow, so a solution that does it fails later, for a reason that doesn't
mention the real cause.

## How we met it

The first whole ring run was rejected at timestep 243, during setup, with error U. Replaying
it in the readable engine showed the pallet docked to the robot and standing exactly where the
undock said. One timestep earlier, another robot's pallet had been in that cell.

## What we do about it

Our planner books cells and times. `fleet/bookings.py` stops whoever plans second from *entering*
a cell that anything else leaves in the same timestep. It did not stop whoever plans second
from *leaving* a cell that an earlier plan's pallet enters in that timestep. `rings.RingChain`
adds that rule for pallets (`tests/test_rings.py`,
`test_a_pallet_may_not_leave_a_cell_as_another_arrives`). The lanes solver never produced the
pattern, so its code is unchanged.
