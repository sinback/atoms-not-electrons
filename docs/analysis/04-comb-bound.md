# A bound on a different layout: the comb

sinback asked for a solver design that throws the lanes out, and then for a doctored bound on
the one that looked best. This is that bound. The tool is [`fleet/analysis/comb_toy.py`](https://github.com/sinback/atoms-not-electrons/blob/07cd72ad21d8cc0d07493e723b12db901606eb46/fleet/analysis/comb_toy.py); every
number below is from running it, and the doctored runs were accepted by the vendored referee.

The toy isn't on `main`: like the other bounds on ideas we didn't build, it stays on `feat/multi-haul`. To rerun it, check out that commit first (`git checkout 07cd72a`), then:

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

## A better ceiling: two rings

sinback then asked whether another layout has a lower ceiling. The comb's walk is 70 moves
because its U is wide: every order crosses the comb at the bottom and again at the top. Shrink
the U to two corridors three cells apart and that crossing nearly disappears.

```
x offset  -1 0 1 2 3 4 5 6 7 8 9
row 0        f   f   f   f   f       dead-end cells to fulfill and rest in
row 1      . . . . . . . . . . .
rows 2-26  O v i i ^ S v i i ^ O     ring 1: down x=0, up x=3; ring 2: down x=5, up x=8
row 27       . . . . . . . . .
```

- **One lap is one order.** A ring's two corridors see four columns of 25: all 100 SKUs.
- **The middle column `S` is shared by both rings.** It holds the five single-pallet SKUs and
  the 20 calmest others. So 175 pallets stand, and 65 full ones are spare.
- **The outer columns `O` have open floor behind them,** so their pallets pull out sideways.
  They take the 25 SKUs that run out most often, busiest lowest. The ends of the other
  columns pull out along the column.

`--layout ring2`, pallets in place and nothing running out, accepted by the referee:

| Run | Finish | Moves per order | Idle per order |
|---|---|---|---|
| A/B comb (from above) | 27,348 | 70.1 | 1.2 |
| **Two rings** | **25,687** | 61.4 | 1.5 |
| Two rings, choosing among the next 4 orders | 25,354 | 60.8 | 0.5 |
| Two rings with real capacities, refills costed in time (`--stock`) | 30,465 | 61.7 | 3.5 + 21.7 refilling |
| The same, choosing among the next 4 orders | 29,880 | 61.2 | 1.7 + 21.0 refilling |

## The fewest pallets that can stand: one ring

sinback asked whether fewer pallets could stand. The floor is 100: every SKU is in at least 167
orders, so one copy of each must always be reachable, and one ring stands exactly one of each.
An earlier run of `--layout ring` scored 33,820, but that was the toy: it gave five robots five
resting cells, and a robot that finds no cell free for good to end its order on can't plan.
With spare resting cells:

| Run | Pallets standing | Finish | Moves per order | Idle per order |
|---|---|---|---|---|
| Two rings | 175 | 25,687 | 61.4 | 1.5 |
| Two rings, choosing among the next 4 orders | 175 | 25,354 | 60.8 | 0.5 |
| **One ring** | **100** | 27,336 | 62.9 | 8.3 |
| **One ring, choosing among the next 4 orders** | **100** | 26,284 | 62.8 | 3.1 |

One ring walks the same and waits more: five robots follow each other round one loop and
can't pass. Which order a robot takes matters far more here than with two rings (it is worth
1,050 against 330), so a better choice of orders should close more of the gap. A single ring
with its service floor is 10 cells wide, which fits beside the racks on either side of the
warehouse; two rings have to stand where a rack is now.

**Refilling is this layout's open question.** Counting from the order list, with demand shared
evenly between a SKU's standing copies, 277 pallets have to be replaced during the run: 214 in
the outer columns, 50 in the inner ones and 13 in the shared one. The 65 spares cover 65 of
those without a trip to the bottom row, leaving 212 trips, which is the Big Order's minimum.
The toy's crude rule does far worse than that count (322 refills, 150 of them charged 60 extra
as "dug out"), because it refills both copies of a SKU when one would do and never steers an
order to the ring that still has stock. Exactly 50 SKUs have a whole-run demand of two pallet
loads or less, so the inner columns could hold SKUs that mostly never need replacing; a real
solver should place by that and steer. If that still digs too often, a two-cell service lane
between each ring's inner columns makes them serviceable for 4 more moves an order (about 800).

**Estimate for a finished two-ring solver:** about 25,500 of steady work, 1,800 to 2,800 for
refilling, and setup that hauls 175 pallets into a block 11 cells wide: **28,000 to 30,000**
before any tuning search.
