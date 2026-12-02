# A bound on a different layout: the comb

sinback asked for a solver design that throws the lanes out, and then for a doctored bound on
the one that looked best. This is that bound. The tool is `fleet/analysis/comb_toy.py`; every
number below is from running it, and the doctored runs were accepted by the vendored referee.

```bash
PYTHONPATH=src python3 -m fleet.analysis.comb_toy --out OUT            # no refills, no setup
node vendor/ti-testbench/cli.mjs OUT/comb_solution.txt OUT/comb_worklist.txt
PYTHONPATH=src python3 -m fleet.analysis.comb_toy --out OUT --stock    # real capacities
```

## Why look elsewhere

The lanes' pickers spend 157 timesteps on an order: 64.5 picking and about 88 walking. An order
has 36.7 different SKUs, and even the rarest SKU is in a sixth of the orders, so a robot has to
pass nearly every SKU on every order. A robot moving along a one-cell corridor passes two
pallets a move, so the floor for the walk is about 50 moves. The other 38 are row switches,
corridor trips and backtracking, and they come from the shape of the lanes.

## The layout

Pallet columns ("teeth") hang down from row 1 with one-cell corridors between them. An order is
one U: down one corridor, across, up another, and fulfill on arriving at the top. Traffic is
one-way, so nobody owns a corridor and all five robots pick.

```
x offset   0 1 2 3 4 5 6 7 8 9 . . . . . . 16
row 0        f         f     f   f   f   f       f: dead-end cells to fulfill and rest in
row 1      . . . . . . . . . . . . . . . . .     robots cross here
rows 2-26  a v A     A ^ a b ^ b ^ b v b v b     v ^: corridors and their direction
row 27     . . . . . . . . . . . . . . . . .
row 28                   s s s s s               the five single-pallet SKUs
row 29     . . . . . . . . . . . . . . . . .
```

- **A corridors (two)** hold the half of the catalogue that needs refilling. The walls marked
  `A` face a two-cell service lane, so a pallet there can be pulled out sideways and driven
  straight down; the most-refilled SKUs stand lowest. 188 of the 212 refills the Big Order
  needs at minimum are for SKUs on those walls.
- **B corridors (four)** hold the other half on shared walls. Those SKUs need no refill at all
  if the robots draw on their copies evenly.
- **Routes:** down A1 and up B1 or B2; down B3 or B4 and up A2. Every route crosses the middle
  of the bottom, where the single-pallet SKUs stand.
- It uses 218 of the 240 pallets. The other 22 are third copies of A SKUs: spare stock.

## What the toy measures

What is doctored: pallets start in place (no setup), and in the first two rows capacity is
unlimited. What is real: the 1,000 orders, five robots, one action a timestep, no shared cells,
no head-on swaps.

| Run | Finish | Moves per order | Idle per order |
|---|---|---|---|
| First idea: teeth over a horizontal "pit" aisle for the refill SKUs | 29,744 | 78.2 | 5.1 |
| A/B comb, 26 cells wide | 28,991 | 78.4 | 1.0 |
| **A/B comb, 17 cells wide (above)** | **27,348** | 70.1 | 1.2 |
| The same, choosing among the next 3 orders | 27,071 | 69.2 | 0.6 |
| The same with real capacities, refills costed in time (`--stock`) | 30,779 | 71.2 | 2.3 + 14.9 refilling |

For comparison, the lanes on a worklist where nothing runs out score about 3% under 36,096,
and that includes about 1,800 of setup: roughly 33,000 of steady work against 27,348 here.

Three things the runs taught:

- **Without a traffic rule the comb is worse than the lanes.** Robots planning whole orders met
  head-on in the corridors: 146 to 166 robot-timesteps an order. One-way routes fixed it, and
  waiting fell to about one timestep an order.
- **Where a robot may stop matters.** With row 0 used for crossing, no cell on it was ever free
  for good, and four robots starved while one worked. Dead-end cells above the corridors fixed it.
- **Width is walking.** The pit's connector and the first A/B plan's gaps each cost 8 moves an
  order. Every order crosses the comb once, so each column of floor costs a move.

## The `--stock` row, and why it is pessimistic

`--stock` uses the real capacities. A refill takes a robot out of the fleet for the drive to
the bottom row and back (twice the distance, plus 8 for handling), and the pallet is away that
long. The robot is not moved on the floor, so the runner never blocks a picker: still a bound.

The toy's refilling is crude, and its 14.9 robot-timesteps an order should come down:

- It made 299 refills where 212 are needed. The 22 spare pallets are never used, and every A
  SKU keeps a part-used copy in each A corridor to the end.
- 45 refills were for pallets on the A walls that don't face the service lane, each charged 60
  extra. Pulling one through the corridor after its opposite pallet has gone should cost nearer
  15, and takes both pallets on one trip.
- Sorting the lane-facing walls so the most-refilled SKUs stand lowest, the 188 refills there
  cost about 8,800 robot-timesteps one at a time: under 9 an order before pairing.

## What is not measured

- **Setup.** Teeth fill like stacks, far end first, and five robots converge on a block 17
  cells wide. The lanes' setup is 1,794. The one thing checked: matching each pallet to the
  nearest slot for its SKU, the comb's 218 pallets travel 3,971 cells in all (18.2 each),
  where a stand-in for the lanes (their five rows, each SKU in a random column) needs about
  6,850 (28.5 each). Shorter hauls, then, but the ordering and crowding are not measured.
- **The runner on the floor.** It crosses rows 27 to 29 under the comb on every trip.
- **Even use of the B copies.** One B SKU with a column emptied early means digging it out.

## Estimate

27,100 to 27,350 of steady work, plus 1,500 to 3,000 for refilling, plus setup of about the
lanes' size: **30,000 to 32,000** before any tuning search, against 36,096.
