# Fleet: four checkout lanes and a refill runner

The first solution that uses all five robots. **Score: 35,985 timesteps**, accepted by the vendored referee and by the strict simulator (the single-robot supermarket in `naive/` scores 172,541).

```bash
PYTHONPATH=src python3 -m fleet                         # under 20 seconds; writes solutions/lanes-2222_35985.txt
node vendor/ti-testbench/cli.mjs solutions/lanes-2222_35985.txt
PYTHONPATH=src python3 -m warehouse simulate solutions/lanes-2222_35985.txt   # our stricter simulator
```

## The ideas, one sentence each

- **Shared shelves.** Five rows of pallets across the top with a lane between each pair. A lane's robot reaches the row above and the row below, so each pallet serves two lanes.
- ***Why four lanes?*** The Big Order has 45 SKUs with three pallets, 50 with two and 5 with one. Rows alternate "three-pallet" SKUs and "two-pallet" SKUs, which gives exactly four lanes full coverage and uses all 240 pallets. The 5 single-pallet SKUs stand against the side walls, beside the corridors every robot uses to fulfill.
- **Rows lean opposite ways.** The three-pallet rows keep their busiest SKUs near the left end, the two-pallet rows near the right, so in each half of a lane a picker mostly picks from one row and rarely switches.
- **One sweep per order.** A picker crosses its lane once, alternating direction, and fulfills at whichever end it finishes.
- **Orders bid for pickers.** When a picker is free, every waiting order bids what it would cost that lane right now: a lot for each pallet that is away or too low, a little for each pallet it would drain. The cheapest order wins (`Solver._choose_order`). Orders in the file are independent, so any order can go to any lane at any time.
- **The fifth robot is the runner: it refills, up to three pallets per trip.** Lanes are two cells wide, so it can pull a nearly empty pallet down out of its row into the lane and pass the lane's picker. It re-grips the pallet onto its west or east side, collects up to two more from the same row, and takes them all to the bottom row. The most urgent pallet is collected last and put back first, so it is away the shortest.
- **The runner is a part-timer.** Refilling turned out to be a relatively low-importance (though, in the lanes solution, high-intensity) requirement: on a doctored worklist where nothing ever runs out, the score is only 3% lower. So whenever nothing needs refilling, the runner takes an order itself, picking alongside that lane's picker, and breaks off mid-order if a picker is waiting on an empty pallet (`Solver._float`).
- **Setup uses re-gripping.** Each pallet is pulled out of its rack sideways, re-gripped from below (`docs/design/docking-geometry.md`) and pushed up into its slot, so slots can be filled in any order by all five robots at once.
- **No collisions by construction.** A robot books every cell it (and any pallet it drags) will occupy, for every timestep of its next few moves. Robots planning later route around the bookings. Nothing is re-planned. See `bookings.py`.

The layout is drawn at the top of `lanes.py`.

## The setup plan (`setup_plan.json`)

Setup is hauling the 240 pallets from the racks to their slots. Here it is optimised as a problem of its own, separate from fulfilling the orders. That works because of the Big Order's size, not because setup and orders are unrelated:

- **The orders do decide where each pallet goes.** The layout puts each SKU's slots by its total demand over the whole order list.
- **With 1,000 orders, that is all they decide.** The shelf has to serve every order, so the best setup is simply the fastest way to fill it, and it is a small part of the run (1,794 of 35,985 timesteps). Once the slots are fixed, the hauls don't read the orders, and a setup-only run takes about a second and gives one exact number with no seed in it.
- **With only a few orders, the two would have to be planned together.** It would pay to haul first, or only, the pallets those orders need, and to start picking before the shelf is full. A solver tried on a smaller worklist than `BIG_ORDER.txt` should not assume this decoupling.

`fleet.setup_search` optimises the setup directly, scoring a plan by when the last robot finishes it. `fleet/setup_plan.json` is the plan it found. `Tuning`'s four setup settings default to it, so they can only change together. JSON can't hold comments, so here is what each key means:

| Key | Meaning | Value now |
|---|---|---|
| `setup` | What the plan scores: [the timestep setup ends, the sum of that over the five robots]. `tests/test_fleet.py` checks that setup really ends at the first number, and before 1,900, so a plan that is switched off or out of date fails the tests | [1794, 8878] |
| `haul_match` | Weight on slot distance when a robot chooses which pallets ride along on a haul | 0.75 |
| `step_in` | Deliver a side pallet by stepping into the empty slot beside its own | true |
| `top_first` | Extra cost per shelf row of depth, so the far rows are filled first | 2.0 |
| `haul_keys` | One number per pallet, indexed by pallet id, added to its distance whenever a robot chooses what to haul next (lower goes sooner). The search's hill climb changes these a few at a time | 240 numbers |

To improve it, run the search with the file as its output. It resumes from the plan already there, and rewrites the file whenever it finds a shorter setup:

```bash
PYTHONPATH=src python3 -m fleet.setup_search --minutes 10 --out fleet/setup_plan.json
```

The test reads the new `setup` value from the file, so nothing else needs changing. To compare without one of the settings, pass 0, False or () for it in `Tuning`.

## History

| Version | Score | What changed |
|---|---|---|
| Four lanes, runner carries one pallet | 52,986 | 253 refills in 253 trips; the runner was busy the whole run and pickers waited on it |
| Runner carries up to three | 47,765 | 269 refills in 121 trips |
| Orders bid for free pickers | 45,691 | Idle time per order 14.1 -> 9.5, backtracking 10.4 -> 7.4; 258 refills in 114 trips |
| Rows lean opposite ways (from sinback/atoms-not-electrons#28, built on the one-pallet runner, where it scored 45,210) | 42,138 | Row switches per order 23.3 -> 13.9, idle 9.5 -> 3.8 |
| BFS fields cached per goal (a speed-up: the run takes 19 s, was 70 s) | 42,001 | Routes differ slightly, so the score moved by 137 |
| Tuning found by `fleet.search` (393 trials, 40 minutes on 4 cores) | 40,797 | 362 of the trials beat the hand-picked values; the median trial scored 41,257 |
| The runner picks orders when nothing needs refilling | 38,268 | It fulfilled 105 of the 1,000 orders; all five robots are now busy about 97% of the run |
| Second search, now including when the runner may pick (520 trials) | 37,106 | 37,291 after 51 trials, then one late improvement |
| Setup hauls of up to three pallets, then a third search (520 trials) | **36,533** | Setup finishes at about 2,220 instead of 2,686; all 20 best trials used three-pallet hauls and none used swaps |
| A picker waits once for a robot on its next standing cell instead of skipping the stop | **36,334** | Mean over 32 seeds fell by about 120 (paired, standard error about 50); 36,334 is the best of 25 seeds tried |
| Setup optimised as its own problem (riders chosen by slot, step-in delivery, far rows first, a setup-only search), then a tuning search (249 trials) | **36,096** | Setup ends at 1,794 instead of 2,218; the mean over 40 seeds falls from about 37,000 to 36,712; no swaps |
| Checkpoint search (`fleet/checkpoint.py`): four single decisions made differently in the last 4,000 timesteps | **35,985** | 571 tail re-runs in 24 minutes, 9 kept; the plan replays byte for byte; no swaps |

Per order, the pickers now spend 64.5 timesteps picking, 59.0 moving along the lane (6.9 of it backtracking), 13.9 switching rows, 14.7 in the corridors and 3.8 idle: 156.9 in all.

## Swaps

`Tuning.swaps` (off by default) lets robots trade cells head-on, which the referee accepts and the written rules arguably forbid. [`SUBMISSIONS.md`](../SUBMISSIONS.md) records every uploaded file and how many head-on swaps it contained; `fleet.analysis.passes` does the counting.

## Measuring a solution

```bash
PYTHONPATH=src python3 -m fleet.analysis.lanes.measure solutions/lanes-2222_35985.txt
```

prints, per order and per lane, how many timesteps the pickers spend picking, crossing the lane, switching between the lane's two rows, in the corridors, backtracking and idle. It reads only the solution file. Use it to check whether a change did what it was meant to.

## Known limitations

Work moved on to a different layout, so these stay open.

- **Pickers walk about 88 moves per order,** against 65 picks (measured with `fleet.analysis.lanes.measure`): 52 crossing the lane, 14 switching between its two rows, 15 in the corridors and 7 backtracking. Walking is the largest cost.
- **Rows 0 and the wall pallets still travel one per trip:** the corridors beside lane 1 are too narrow for a robot with a pallet on each side.
- **The solver is specific to the Big Order's pallet counts** (45 / 50 / 5). It asserts if a row can't hold its SKUs.

## Deadlocks we hit, and the rules that prevent them

Robots only ever wait for each other in two ways, and both were found by the run getting stuck:

- A picker waiting for a pallet stood where the runner needed to stand to put that pallet back. Now a picker with nothing it can pick moves to the far end of its lane whenever the runner has work in that lane.
- The runner, unable to put a pallet back, rested on the cell a picker needed. Now the runner backs off to the open floor after a few failed tries.

## The row lean, and a deadlock it can trigger

Every row used to put its busiest SKUs in the middle, so mid-lane both rows held SKUs most orders need and pickers zigzagged between them: 23.3 row switches per order, score 52,986. `column_order` in `lanes.py` now centres the three-pallet rows' busiest SKUs 1.5 columns from the left end and the two-pallet rows' 1.5 from the right. Measured with `fleet.analysis.lanes.measure`, all scores confirmed by the referee:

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

Row switches stop falling at about 14; the rest of the gain is less waiting, which `fleet.analysis.lanes.measure` counts as idle but can't explain by itself.

**The deadlock is in the planning, not the layout.** With the busiest SKUs in the very end columns, the runner came to refill a starved pallet at (4, 6) and stood at (3, 7), while lane 3's picker stood at (4, 7) wanting (3, 7) for the pallet at (3, 6). Each was parked on the cell the other needed, and the other three pickers were waiting on starved pallets the runner never reached. The current layout stays 1.5 columns in and completes, but it is one column from that cliff: a change to the runner or to how orders are handed out could tip it over, and `python3 -m pytest tests/test_fleet.py`, which runs the whole solver and pins the score, is the check.

## Code quality: deliberately lighter here

Like `naive/`, this is outside `src/` and so outside the coverage and dead-code gates. It is linted and formatted. `tests/test_fleet.py` has the real referee check the setup phase on every run (all five robots moving at once), and then run the whole solver and check the score (about twenty seconds). Solution files aren't committed.

## Checkpoint search: improving a run from the middle

`fleet/checkpoint.py` improves a finished run without starting again from timestep 0. It
saves the solver's whole state every 500 timesteps, then repeatedly goes back to one of
those checkpoints, makes one decision differently (a "nudge"), re-runs only the rest, and
keeps the new ending if it finishes sooner. The result is a list of (timestep, nudge)
pairs that reproduces the run exactly.

```bash
PYTHONPATH=src python3 -m fleet.improve --minutes 20 --rounds 2
```

### Using it with a different solver

Recommendations on designing a solver for it, choosing nudges, how long to run it and how to
check a result are in [`docs/handoff/checkpoint-search.md`](../docs/handoff/checkpoint-search.md).

The search knows nothing about lanes, shelves or this layout. A new solver can use it by
providing eight things (the `Checkpointable` contract in `fleet/checkpoint.py`):

| | What it must do |
|---|---|
| `now` | The timestep the run has reached |
| `advance(until, give_up_at)` | Run on until `now` reaches `until`, or to the end. Return False if stuck or past `give_up_at` |
| `finished()`, `score()` | Whether the run is complete, and its score (lower is better) |
| `snapshot()`, `restore(snapshot)` | Save the whole state; go back to it. One snapshot must survive many restores |
| `nudge(rng)` | Pick one decision to make differently from now on, apply it, return it |
| `solution_text()` | The solution file's contents |

and a module-level function that builds a fresh solver from a list of nudges, applying each
at its timestep (`fleet/improve.py` is the one for this solver, about twenty lines).
`tests/test_checkpoint.py` shows the whole contract on a toy solver in forty lines.

Three things that matter, learned while building it:

- **The solver must be deterministic**, and stopping at `until` must not change what happens
  next. Keep the clock on the solver object, not in a local variable of the main loop.
- **A snapshot must not share anything that changes later.** Our first version saved only
  the length of the action list and cut it back on restore. That is wrong as soon as a
  failed attempt has overwritten the tail. `Fleet.snapshot` now freezes the actions so far
  into chunks that snapshots share. If the new solver keeps `fleet/bookings.py`, it gets
  `Fleet.snapshot` and `Fleet.restore` as they are.
- **Check a searched result two ways**: replay its nudge list from scratch and compare the
  solution text byte for byte, and give the file to the referee. The bug above passed
  neither.

Nudges are the solver's own business. This solver has four (see `Solver.apply`): a robot
waits a few timesteps, the next order handed out is the second or third cheapest, refills
count as due sooner or later for a while, and the sidestep choices are reseeded.

