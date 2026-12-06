# Design note: a docked pallet can't turn, but the robot can re-grip

> **Status:** a rule of the game we confirmed against the referee, and an option the lanes solver (`fleet/`) now builds on; the naive solvers don't use it. Both behaviors below were checked with small hand-written solutions run through `node vendor/ti-testbench/cli.mjs`.

## The rule

There are five actions: move, pick, dock, undock, fulfill. None of them turns anything. When a robot moves, each docked pallet shifts by the same step, so **while a pallet is docked it stays on the same side of its robot.**

`dock` only needs the pallet to be adjacent, on any side. So a robot can change which side a pallet is on by **re-gripping**:

1. `undock` (1 timestep). The pallet stays where it is.
2. Walk around it to another side: 2 moves for a neighboring side, 4 for the opposite side. Those cells must be free.
3. `dock` again (1 timestep).

A quarter turn costs 4 timesteps and a half turn costs 6. The pallet doesn't move; the robot changes sides.

## A hard limit that re-gripping doesn't remove

A robot standing on row 39 can't have a pallet on its south side, because that cell is off the grid. The referee rejects the move onto row 39 with `error F` (docked pallet would move out of bounds). So **at most three pallets can be refilled per visit** (west, east, north), even though a robot can dock four. The mirror image holds on row 0: no pallet on the north side while fulfilling.

`advertisements.md` describes a mobile shelf whose four pallets refill "in a single tick". Three is the real maximum.

## What our solvers do today

The naive solvers (`naive/`) never re-grip. A pallet in the racks can only be reached from its aisle, so it's always docked from the west or east, and the supermarket's shelf was shaped around that: row 2 fills from both ends inward, and row 0 leaves gaps, so that the robot always has a cell to stand in beside the pallet it's placing. That was a simplification we chose, not something the rules force.

The lanes solver (`fleet/lanes.py`) does re-grip, in two places. In setup, every pallet is pulled sideways out of its rack, re-gripped from below and pushed up into its slot, so slots can be filled in any order by all five robots at once. And the refill runner re-grips pallets onto its west and east sides to carry up to three per trip, then re-grips each side pallet below its slot to push it back in. STORYTELLING, Milestone 6, "Setup, and the re-grip that made it parallel", tells how that came about.

## What it buys

Re-gripping buys freedom for a few timesteps per pallet. Written before any solver used it; the lanes solver's setup turned out to be the first item:

- **Any pallet can go in any shelf cell,** whichever rack column it came from. That would remove the shelf's fill order, and probably the two overflow pallets on row 3.
- **Pull out sideways, then carry above.** A pallet docked on the north side can be dropped straight down an aisle to row 39 and pushed straight back.
- **Assemble a three-pallet shelf** from pallets that all started on the same side of their racks.

## A note on realism

A real robot could probably turn a docked pallet in place, without setting it down. This game has no such action, so here "rotation" always means putting the pallet down and picking it up from another side, and it needs free floor around the pallet to do it. A design that depends on turning in a tight space works on a real floor before it works in this simulation.
