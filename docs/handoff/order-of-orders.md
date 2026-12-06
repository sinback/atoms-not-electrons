# Handoff: order-of-orders

Written on 2 December 2026 for the next working session, which starts with none of the
earlier conversation. Read `CLAUDE.md` first (it has the rules), then this, then
`fleet/README.md`. `STORYTELLING.md`, "Milestone 6", has the full history with numbers.

## The goal of the next session

Lower the score by choosing better **which order each robot picks next, and when**. We
call that "order-of-orders". Setup (hauling pallets from the racks to the shelf) was the
theme of 2 December and is closed: don't reopen it unless sinback asks.

sinback wants to be high on the leaderboard and takes gains of about 100 timesteps
seriously. They trust numbers over reasoning.

## Where things stand

| | |
|---|---|
| Branch | `feat/multi-haul` and `feat/tuned-36533` point at the same commit; work on either |
| Best score | **35,985**, accepted by the referee, 0 head-on swaps. It is 36,096 (see "Banking" at the end) improved by checkpoint search on 3 December; the four nudges are the default of `Tuning.nudges` |
| Leaderboard | Uploaded 2 December: **#20**. Above us then: 35,600 at #19 and 35,055 at #18 |
| Run the solver | `PYTHONPATH=src python3 -m fleet` (about a minute; writes `solutions/lanes-2222_<score>.txt`) |
| Check with the referee | `node vendor/ti-testbench/cli.mjs solutions/<file>` |
| Checks before pushing | `ruff check . && ruff format --check .`, `python3 -m pytest --cov`, `vulture` |
| Record of uploads | `SUBMISSIONS.md` (sinback uploads; we never do) |

The design in one paragraph: five pallet rows at the top of the warehouse with four
two-cell lanes between them. Robots 0 to 3 each own a lane and pick orders by sweeping
along it. Robot 4 refills pallets on the bottom row, and picks orders in someone's lane
when nothing needs refilling. Every robot plans a short "chain" of timesteps and books the
cells it will use; later planners route around those bookings; nothing is re-planned.

## Where order-of-orders lives in the code

All in `fleet/lanes.py`:

- `Solver.orders.unassigned`: the orders nobody has taken yet.
- `Solver._choose_order(lane, side)`: **the auction.** When a picker is free, every
  unassigned order bids what it would cost that lane right now, and the cheapest wins. A
  stop whose pallet is away, about to be collected, or holds too little costs
  `Tuning.blocked`; any other stop costs `Tuning.drain` times the fraction of the pallet's
  stock it takes. `Tuning.jitter` and `Tuning.seed` add noise.
- `Solver._turn_around(robot, now)`: at a lane end, the robot fulfils its finished order
  and calls the auction for its next one. This is the only place orders are handed out.
- `Solver._choose_lane(side)`: which lane robot 4 joins when it picks.
- `Solver._next_stop(robot, now)`: the stops of one order, in lane order; skips a stop
  that can't be planned and comes back for it ("backtracking").

So today the choice is **greedy, one order at a time, at the moment a robot is free.**
Nothing looks ahead: not at what the other lanes will need, not at when refills are due,
not at how the run will end.

## What we already know that bears on it

Every number here was measured; the place to verify it is given.

- **Orders are independent of each other.** No two SKUs are ordered together more than
  chance predicts (Jaccard 0.312, the same as random). STORYTELLING, "Checked against
  numbers we already had".
- **Every order spans the whole lane.** An order has 36.7 stops on average out of 95
  SKUs, and no SKU is rare (the rarest is in 167 of 1,000 orders). So there is little to
  gain from grouping orders by where their SKUs are.
- **Demand is very uneven.** The top 10 SKUs are 44% of all items and 73% of the refill
  work. SKU 0 is in 995 orders. STORYTELLING, "Reading the instructions again".
- **Per order, a picker spends about 155 timesteps**: picking 65.6, along the lane 56.2
  (3.2 of it backtracking), switching rows 14.3, corridor 14.7, idle 2.9. Measured at
  36,533 with `python3 -m fleet.analysis.lanes.measure <solution file>`. Picking is fixed by the
  worklist. The lane crossing is near a hard limit for fixed shelves.
- **The seed alone moves the score by hundreds** (range roughly 36,300 to 37,500 over
  the seeds we tried; for scale, `docs/analysis/01-what-makes-a-good-seed.md` measured a
  standard deviation of 226 over 100 seeds, at an earlier tuning). The seed changes nothing but which order goes where. That spread is
  direct evidence that order choice matters at the 1 to 3% level, and that we find good
  orderings only by luck. `docs/analysis/01-what-makes-a-good-seed.md` studied 100 seeds:
  good ones differ in backtracking and idle time, in how ragged the finish is (a picker
  sits finished for 83 to 230 timesteps at the end), and in how many orders robot 4 picks.
- **What makes a picker skip a stop** (655 occasions over four seeds): the standing cell
  is taken by the other robot picking in the same lane (402), the pallet is away being
  refilled (190), refill traffic (36), out of stock (17), other (10). STORYTELLING, "Two
  fixes from the studies". A picker now waits once before skipping, worth about 120.
- **If two robots could share every standing cell, the score would drop by about 430**
  (1.2%). That is the whole prize for avoiding in-lane conflicts. STORYTELLING, "Checked
  before building: a second copy".
- **Refilling costs about 12.6% of the score, not 3%.** Corrected on 3 December. With
  pallets that never run out, today's solver scores 31,919 on every seed, against a mean
  of 36,533 over six seeds as it is: about 4,600 timesteps. The 3% figure we quoted for
  days was measured when robot 4 did nothing but refill, so removing refills then only
  removed the pickers' waiting. Now robot 4 picks whenever it is free, so every
  timestep of refilling is a timestep of picking lost. Measured on the 36,096 file with
  `python3 -m fleet.analysis.refill_time`: robot 4 does all 117 trips and spends 52.5% of
  its time after setup on them (17,976 robot-timesteps). A trip is about 154 timesteps:
  35 walking to the first pallet, 51 carrying down (including collecting the others), 51
  carrying back, 10 docking and undocking, 3 walking round a pallet, 4 walking back to
  picking. `docs/analysis/03-refill-audit.md` found the *timing* of refills near its
  limit; it did not look at who does them or how far they walk.

## What has been tried on order choice

| Idea | Result | Where |
|---|---|---|
| The auction itself | 47,765 → 45,691 | STORYTELLING, "Orders bid for pickers" |
| Tuning its numbers by search | part of 42,001 → 36,533 | `fleet/search.py` |
| Hand the last orders out largest-first, to even the finish | Lost: +7 to +215 over 8 seeds | "Two fixes from the studies" |
| Stop refilling near the end of the run | No gain for the last 5 orders (37,046 against 37,065), worse beyond that | "Three studies" |
| Skip refills that the remaining orders don't need | Lost: 38,893 against 37,065 | same |
| A fixed order sequence with refills planned around it | Set aside, never built | "The tanker we didn't build" |

Not tried: any look-ahead; assigning orders to lanes in advance; choosing an order with
the *other* robot in the lane in mind; planning the last 50 orders as one problem;
letting a robot hold more than one order at a time.

## Instruments that exist

- `fleet.analysis.lanes.measure`: per-order time by kind, from a solution file.
- `fleet/analysis/lanes/seeds.py`, `waiting.py`, `refill_audit.py`: the three studies, re-runnable.
  The solver keeps `Solver.logs` (`fulfils`, `skips` and `refills`) for them.
- `fleet/analysis/lanes/paired.py`: runs a baseline tuning and any number of variants on the
  same seeds and prints each difference with its standard error.
  `PYTHONPATH=src python3 -m fleet.analysis.lanes.paired '{}' '{"wait_for_cell": 0}' --seeds 16`.
  **Never judge a change on one run.** Sixteen seeds resolve about 100 timesteps; 48
  resolve about 40. A new idea goes in as a `Tuning` field, off by default, so it can be
  compared this way.
- `fleet/search.py`: hill climb over `Tuning` for the full run.
  `fleet/setup_search.py`: the same for setup alone.
- Bounding by doctoring: change the worklist or switch off a rule inside the planner to
  see the most an idea could give, before building it. This has saved days.

## How sinback likes to work

- Run a plan past them before a large build; just do small measurements.
- Bound it before building it. Report results that lose as plainly as ones that win.
- Say whether a fact came from a run in the session or from memory.
- Update `STORYTELLING.md` after each result, and `SUBMISSIONS.md` before handing over
  any file (with its head-on swap count, from `fleet.analysis.passes`).
- Upload policy: a new strategy is worth an upload if it improves the score at all; the
  same strategy tuned further needs a large improvement.
- Commit and push as you go; the container is temporary.

## Lessons from 2 December that carry over

- **A deterministic sub-problem should be judged by its own exact number**, not through
  the noisy full run. Order-of-orders is not deterministic in that sense, so seeds matter
  there.
- **Greedy choices nudged by weights have a ceiling.** For setup, three "obviously
  right" orderings lost because each robot still decided alone. The same may be true of
  the auction: it may need a plan for the fleet, not a better bid.
- **Ask who the agent is.** Setup improved most when pallets and slots, not robots, were
  the thing being planned for. For orders: is the robot choosing an order, or should the
  set of orders be choosing robots and times?
- **Hand-overs don't pay in a warehouse this small.** Two transfer schemes lost to plain
  trips; a hand-over costs 2 robot-timesteps and trips are only 6 above the floor.

## Open questions for the next session

These are untested ideas, listed so nobody has to rediscover them. sinback's own ideas go
at the top of this list.

- (sinback: add yours here)
- **The lanes are not equal, and the auction doesn't know it.** Orders are fulfilled on the
  top row, so a picker in a lower lane walks further to hand each order in. Measured on
  the 36,096 file with `fleet.analysis.lanes.measure`, corridor timesteps per order are 6.7, 11.8, 17.6
  and 23.6 for lanes 1 to 4, and the whole order takes 145.5, 151.7, 161.9 and 161.0. The
  pickers did 235, 226, 211 and 212 orders. So an order costs about 16 timesteps more in
  lane 4 than in lane 1, and that cost is the same whatever the order holds, while the
  picking and walking inside the lane grow with the order's size. Two things follow that
  nobody has tried: give the lower lanes the *larger* orders, so the fixed walk is paid
  fewer times; and let robot 4 do its picking in the top lanes. Simple arithmetic bounds
  both before building: the 649 orders picked in lanes 2 to 4 pay about 5, 11 and 17
  timesteps more than a lane 1 order, some 7,000 robot-timesteps in all. Only the part
  that moves when orders are dealt differently can be won, not the whole.
- **Two applicants are a thousand timesteps ahead** (35,055 and 35,600 against our 36,096).
  On 2 December we thought that was more than any ceiling left in this design. That was
  wrong, because we were under-counting refilling (see "Refilling costs about 12.6%"
  above). Refilling is the one pool big enough to hold a thousand timesteps: about 4,600
  in all. Removing in-lane conflicts is worth 1.2% at most and order luck 1 to 3%.
- How good is the best ordering we could ever find? A bound is needed before building:
  for example, the best of several hundred seeds, or an auction that is allowed to peek
  at the true cost by simulating each candidate order before choosing.
- The ragged finish costs 83 to 230 timesteps and the one fix tried lost. Would planning
  the last N orders together, as a small exact problem, do better?
- Two robots in one lane collide over the same busy pallets. Could the auction give robot
  4 orders that keep it out of step with the lane's owner?
- Should lanes be balanced by work remaining, so all five robots finish together?
- Does the order of orders change how many refills are needed, or only when?

## Banking

Done on 2 December.

- **Setup plan on by default.** `fleet/setup_plan.json` holds the rider-matching weight
  (0.75), step-in (on), far-rows-first (2.0) and 240 per-pallet priorities. `Tuning`'s
  defaults read from it, and `tests/test_fleet.py` fails unless all are on and setup ends
  at timestep 1,794 (it was 2,218).
- **Default score 36,096** (`python3 -m fleet` writes `solutions/lanes-2222_36096.txt`;
  `solutions/` is not committed, so regenerate it). The referee's code accepts it. 0
  head-on swaps, 188 follows.
- **Mean over 40 seeds on the new setup: 36,712**, against about 37,000 before.
- The tuning search that found it ran 28 minutes (249 trials) from the new setup and
  changed only the seed (166), `enough` (0.952) and `nap` (4).
- Per order the pickers still spend 154.7 timesteps: pick 65.8, along the lane 55.9
  (backtracking 2.9), row switch 14.1, corridor 14.7, idle 3.3. Note the corridor column:
  6.7 for lane 1 up to 23.6 for lane 4, simply because lower lanes are further from the
  top row where orders are fulfilled.
- sinback may decide on 3 December that the assignment is done rather than work on
  order-of-orders. Ask before starting.
