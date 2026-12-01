# Fleet: four checkout lanes and a refill runner

The first solution that uses all five robots. **Score: 45,210 timesteps**, accepted by the vendored referee and by the strict simulator (the single-robot supermarket in `naive/` scores 172,541).

```bash
PYTHONPATH=src python3 -m fleet                         # about 2 minutes; writes solutions/fleet_lanes.txt
node vendor/ti-testbench/cli.mjs solutions/fleet_lanes.txt
```

## The idea, one sentence each

- **Shared shelves.** Five rows of pallets across the top with a lane between each pair. A lane's robot reaches the row above and the row below, so each pallet serves two lanes.
- **Why four lanes.** The Big Order has 45 SKUs with three pallets, 50 with two and 5 with one. Rows alternate "three-pallet" SKUs and "two-pallet" SKUs, which gives exactly four lanes full coverage and uses all 240 pallets. The 5 single-pallet SKUs stand against the side walls, beside the corridors every robot uses to fulfill.
- **Rows lean opposite ways.** The three-pallet rows keep their busiest SKUs near the left end, the two-pallet rows near the right, so in each half of a lane a picker mostly picks from one row and rarely switches.
- **One sweep per order.** A picker crosses its lane once, alternating direction, and fulfills at whichever end it finishes.
- **A runner refills.** The fifth robot pulls a nearly empty pallet down out of its row, carries it to the bottom row and puts it back. Lanes are two cells wide so that it can.
- **Setup uses re-gripping.** Each pallet is pulled out of its rack sideways, re-gripped from below (`docs/design/docking-geometry.md`) and pushed up into its slot, so slots can be filled in any order by all five robots at once.
- **No collisions by construction.** A robot books every cell it (and any pallet it drags) will occupy, for every timestep of its next few moves. Robots planning later route around the bookings. Nothing is re-planned. See `core.py`.

The layout is drawn at the top of `lanes.py`.

## Where the 45,210 timesteps go

Counted from the solution file: 64,506 picks, 1,000 fulfills, 745 docks and as many undocks, and 131,334 moves. Five robots over 45,210 timesteps is 226,050 robot-timesteps, so about 27,700 (12%) are spent waiting.

| Phase | Cost |
|---|---|
| Setup: all 240 pallets to their slots | done by timestep 2,686 |
| The runner | 255 refills; it is busy almost the whole run |
| Each picker | about 41,500 actions |

The runner is the bottleneck: pickers wait for pallets that are away being refilled.

## Measuring a solution

```bash
PYTHONPATH=src python3 -m fleet.measure solutions/fleet_lanes.txt
```

prints, per order and per lane, how many timesteps the pickers spend picking, crossing the lane, switching between the lane's two rows, in the corridors, backtracking and idle. It reads only the solution file. Use it to check whether a change did what it was meant to.

## Known weaknesses (the next rungs)

- The runner carries one pallet per trip; it could carry three.
- Pickers walk about 90 moves per order (`fleet.measure`): 61 along the lane, 14 switching rows and 15 in the corridors.
- Orders are handed out in file order; nothing matches orders to the lane whose stock suits them.
- The solver is specific to the Big Order's pallet counts (45 / 50 / 5). It asserts if a row can't hold its SKUs.

## The row lean, and a deadlock it can trigger

Every row used to put its busiest SKUs in the middle, so mid-lane both rows held SKUs most orders need and pickers zigzagged between them: 23.3 row switches per order, score 52,986. `column_order` in `lanes.py` now centres the three-pallet rows' busiest SKUs 1.5 columns from the left end and the two-pallet rows' 1.5 from the right. Measured with `fleet.measure`, all scores confirmed by the referee:

| Busiest SKUs centred at (three-pallet rows / two-pallet rows) | Score | Row switches per order | Backtracking | Idle |
|---|---|---|---|---|
| x = 29.5 / 29.5 (the old centre-out layout) | 52,986 | 23.3 | 10.6 | 35.4 |
| 22.5 / 36.5 | 50,677 | 17.3 | 11.5 | 30.4 |
| 19.5 / 39.5 | 49,857 | 16.0 | 11.7 | 28.2 |
| 16.5 / 42.5 | 48,444 | 15.3 | 10.7 | 23.7 |
| 13.5 / 45.5 | 48,079 | 14.7 | 11.0 | 23.3 |
| 10.5 / 48.5 | 47,205 | 14.3 | 10.6 | 20.2 |
| 7.5 / 51.5 | 46,484 | 14.1 | 10.5 | 17.8 |
| 5.5 / 53.5 | 46,034 | 14.0 | 10.8 | 16.2 |
| **4.5 / 54.5 (now)** | **45,210** | **14.0** | **9.3** | **14.4** |
| 3.5 / 55.5, and fully to the ends | deadlock at timestep ~9,800 | | | |
| fully to the ends, but the 4 busiest kept central | 49,314 | 17.2 | 12.0 | 24.7 |

Row switches stop falling at about 14; the rest of the gain is less waiting, which `fleet.measure` counts as idle but can't explain by itself.

**The deadlock is in the planning, not the layout.** With the busiest SKUs in the very end columns, the runner came to refill a starved pallet at (4, 6) and stood at (3, 7), while lane 3's picker stood at (4, 7) wanting (3, 7) for the pallet at (3, 6). Each was parked on the cell the other needed, and the other three pickers were waiting on starved pallets the runner never reached. The current layout stays 1.5 columns in and completes, but it is one column from that cliff: a change to the runner or to how orders are handed out could tip it over, and `FLEET_FULL=1 python3 -m pytest tests/test_fleet.py` is the check.

## Code quality: deliberately lighter here

Like `naive/`, this is outside `src/` and so outside the coverage and dead-code gates. It is linted and formatted. `tests/test_fleet.py` has the real referee check the setup phase on every run (all five robots moving at once), and the full two-minute run when `FLEET_FULL=1`. Solution files aren't committed.
