# Fleet: four checkout lanes and a refill runner

The first solution that uses all five robots. **Score: 52,986 timesteps**, accepted by the vendored referee and by the strict simulator (the single-robot supermarket in `naive/` scores 172,541).

```bash
PYTHONPATH=src python3 -m fleet                         # about 2 minutes; writes solutions/fleet_lanes.txt
node vendor/ti-testbench/cli.mjs solutions/fleet_lanes.txt
```

## The idea, one sentence each

- **Shared shelves.** Five rows of pallets across the top with a lane between each pair. A lane's robot reaches the row above and the row below, so each pallet serves two lanes.
- **Why four lanes.** The Big Order has 45 SKUs with three pallets, 50 with two and 5 with one. Rows alternate "three-pallet" SKUs and "two-pallet" SKUs, which gives exactly four lanes full coverage and uses all 240 pallets. The 5 single-pallet SKUs stand against the side walls, beside the corridors every robot uses to fulfill.
- **One sweep per order.** A picker crosses its lane once, alternating direction, and fulfills at whichever end it finishes.
- **A runner refills.** The fifth robot pulls a nearly empty pallet down out of its row, carries it to the bottom row and puts it back. Lanes are two cells wide so that it can.
- **Setup uses re-gripping.** Each pallet is pulled out of its rack sideways, re-gripped from below (`docs/design/docking-geometry.md`) and pushed up into its slot, so slots can be filled in any order by all five robots at once.
- **No collisions by construction.** A robot books every cell it (and any pallet it drags) will occupy, for every timestep of its next few moves. Robots planning later route around the bookings. Nothing is re-planned. See `core.py`.

The layout is drawn at the top of `lanes.py`.

## Where the 52,986 timesteps go

Counted from the solution file: 64,506 picks, 1,000 fulfills, 743 docks and as many undocks, and 151,044 moves. Five robots over 52,986 timesteps is 264,930 robot-timesteps, so about 47,000 (18%) are spent waiting.

| Phase | Cost |
|---|---|
| Setup: all 240 pallets to their slots | done by timestep 2,738 |
| The runner | 253 refills; it is busy almost the whole run |
| Each picker | about 44,000 actions |

The runner is the bottleneck: pickers wait for pallets that are away being refilled.

## Measuring a solution

```bash
PYTHONPATH=src python3 -m fleet.measure solutions/fleet_lanes.txt
```

prints, per order and per lane, how many timesteps the pickers spend picking, crossing the lane, switching between the lane's two rows, in the corridors, backtracking and idle. It reads only the solution file. Use it to check whether a change did what it was meant to.

## Known weaknesses (the next rungs)

- The runner carries one pallet per trip; it could carry three.
- Pickers walk about 110 moves per order: the sweep, the zigzag between a lane's two rows, and the corridor trips to row 0.
- Orders are handed out in file order; nothing matches orders to the lane whose stock suits them.
- The solver is specific to the Big Order's pallet counts (45 / 50 / 5). It asserts if a row can't hold its SKUs.

## Code quality: deliberately lighter here

Like `naive/`, this is outside `src/` and so outside the coverage and dead-code gates. It is linted and formatted. `tests/test_fleet.py` has the real referee check the setup phase on every run (all five robots moving at once), and the full two-minute run when `FLEET_FULL=1`. Solution files aren't committed.
