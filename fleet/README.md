# Fleet: four checkout lanes and a refill runner

The first solution that uses all five robots. **Score: 45,691 timesteps**, accepted by the vendored referee and by the strict simulator (the single-robot supermarket in `naive/` scores 172,541).

```bash
PYTHONPATH=src python3 -m fleet                         # about 2 minutes; writes solutions/fleet_lanes.txt
node vendor/ti-testbench/cli.mjs solutions/fleet_lanes.txt
```

## The idea, one sentence each

- **Shared shelves.** Five rows of pallets across the top with a lane between each pair. A lane's robot reaches the row above and the row below, so each pallet serves two lanes.
- **Why four lanes.** The Big Order has 45 SKUs with three pallets, 50 with two and 5 with one. Rows alternate "three-pallet" SKUs and "two-pallet" SKUs, which gives exactly four lanes full coverage and uses all 240 pallets. The 5 single-pallet SKUs stand against the side walls, beside the corridors every robot uses to fulfill.
- **One sweep per order.** A picker crosses its lane once, alternating direction, and fulfills at whichever end it finishes.
- **Orders bid for pickers.** When a picker is free, every waiting order bids what it would cost that lane right now: a lot for each pallet that is away or too low, a little for each pallet it would drain. The cheapest order wins (`Solver._choose_order`). Orders in the file are independent, so any order can go to any lane at any time.
- **A runner refills, up to three pallets per trip.** The fifth robot pulls a nearly empty pallet down out of its row (lanes are two cells wide so that it can), re-grips it onto its west or east side, collects up to two more from the same row, and takes them all to the bottom row. The most urgent pallet is collected last and put back first, so it is away the shortest.
- **Setup uses re-gripping.** Each pallet is pulled out of its rack sideways, re-gripped from below (`docs/design/docking-geometry.md`) and pushed up into its slot, so slots can be filled in any order by all five robots at once.
- **No collisions by construction.** A robot books every cell it (and any pallet it drags) will occupy, for every timestep of its next few moves. Robots planning later route around the bookings. Nothing is re-planned. See `core.py`.

The layout is drawn at the top of `lanes.py`.

## History

| Version | Score | What changed |
|---|---|---|
| Four lanes, runner carries one pallet | 52,986 | 253 refills in 253 trips; the runner was busy the whole run and pickers waited on it |
| Runner carries up to three | 47,765 | 269 refills in 121 trips |
| Orders bid for free pickers | **45,691** | Idle time per order 14.1 -> 9.5, backtracking 10.4 -> 7.4; 258 refills in 114 trips |

## Measuring a solution

```bash
PYTHONPATH=src python3 -m fleet.measure solutions/fleet_lanes.txt
```

prints, per order and per lane, how many timesteps the pickers spend picking, crossing the lane, switching between the lane's two rows, in the corridors, backtracking and idle. It reads only the solution file. Use it to check whether a change did what it was meant to.

## Known weaknesses (the next rungs)

- **Pickers walk about 97 moves per order,** against 65 picks (measured with `fleet.measure`): 52 crossing the lane, 23 switching between its two rows, 14 in the corridors and 7 backtracking. They stand idle for another 9.5. Walking is now the largest cost.
- **Rows 0 and the wall pallets still travel one per trip:** the corridors beside lane 1 are too narrow for a robot with a pallet on each side.
- **The solver is specific to the Big Order's pallet counts** (45 / 50 / 5). It asserts if a row can't hold its SKUs.

## Deadlocks we hit, and the rules that prevent them

Robots only ever wait for each other in two ways, and both were found by the run getting stuck:

- A picker waiting for a pallet stood where the runner needed to stand to put that pallet back. Now a picker with nothing it can pick moves to the far end of its lane whenever the runner has work in that lane.
- The runner, unable to put a pallet back, rested on the cell a picker needed. Now the runner backs off to the open floor after a few failed tries.

## Code quality: deliberately lighter here

Like `naive/`, this is outside `src/` and so outside the coverage and dead-code gates. It is linted and formatted. `tests/test_fleet.py` has the real referee check the setup phase on every run (all five robots moving at once), and the full two-minute run when `FLEET_FULL=1`. Solution files aren't committed.
