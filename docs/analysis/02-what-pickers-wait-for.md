# What the pickers wait for, and go back for

Issue: sinback/atoms-not-electrons#31. Run: the default solver, score 37,106.

**Short answer.** Backtracking is concentrated: 6 pallets cause half of it and 15 cause 80%, all of them belonging to the busiest SKUs at the very ends of the lanes. Its main cause is not stock. The picker finds the standing cell booked, and in most of those cases the runner is the robot standing there. Idle time is spread more widely: half of it is waits planned into routes, and the largest single item is one wall pallet. All idle time and backtracking together are worth at most about 3.7% of the run.

## How to reproduce

```bash
PYTHONPATH=src python3 -m fleet
PYTHONPATH=src python3 -m fleet.analysis.lanes.measure solutions/lanes-2222_37106.txt
PYTHONPATH=src python3 -m fleet.analysis.lanes.waiting --compare solutions/lanes-2222_37106.txt
```

The first command writes the 37,106 solution. The third runs the solver again with its skip log on and checks that the run wrote exactly the same bytes. It then replays the file for the pickers (robots 0 to 3) and blames each idle timestep and each backtracking move on a pallet. Each takes about 20 seconds. All the numbers below come from the third command's output, which is copied in full at the end, or from arithmetic on it that is shown.

`fleet.analysis.lanes.measure` reports, per order: idle 3.1, of which backtracking 4.1. The issue estimated about 3 and about 6. The 6 is an older figure (the fleet README's history table gives 6.9 for an earlier version).

## Method

**The log.** `Solver.logs.skips` (in `fleet/lanes.py`, off by default) records every stop a picker skips, as (timestep, robot, pallet, reason):

- **empty**: the pallet's stock is used up (`_next_stop`), or a wall pallet is short (`_wall_picks`);
- **away**: the pallet is docked to the runner, about to be, or not yet back in its slot;
- **booked**: the picker couldn't plan its way to the standing cell and stay there for the picks. Another robot has booked the cell, or the route to it.

Recording appends to a list and changes nothing else. `--compare` checks this byte for byte, and `tests/test_fleet.py` now runs the pinned 37,106 test with the log on.

**Counting.** Idle timesteps and backtracking moves are counted exactly as `fleet.analysis.lanes.measure` counts them, and the script checks that its totals equal `measure`'s.

- Idle: a timestep with no action, after the picker's first pick and up to its last fulfill. The 343 idle timesteps after a picker's last fulfill are not counted, as in `measure`.
- Backtracking: per order, `measure` takes the moves along the lane minus the spread of the cells reached. The script finds the individual moves that make up that difference: each along-move that doesn't widen the order's range. They come in three kinds:
  - **backward**: away from the end where the order is fulfilled;
  - **retrace**: back towards that end, over cells already covered;
  - **first**: the order's first along-move. `measure` starts the range at that move's destination, not at the cell the robot came from, so this move always counts. That is 888 moves, exactly one per order, and none of it is backtracking. **So `measure` overstates backtracking by 1.0 per order: the real figure is 2,791 moves, 3.14 per order, not 4.14.** This analysis doesn't change `measure`.

**Blame.** Each idle timestep and each backward move is blamed on the picker's most recently skipped stop that it hadn't picked yet. A stop counts as picked at the robot's next pick from that pallet's slot. A picker that can't pick tries again every few timesteps and skips all its blocked stops each time, so several stops can share the latest timestep. The blame then goes to the one the robot picked first afterwards, whose wait actually ended. Two kinds of event have no outstanding stop to blame:

- A **retrace** happens after the robot has picked the pallet it went back for. It takes the blame of the order's latest backward move.
- An **idle timestep with nothing outstanding** is a wait the picker planned into its route. `Chain.walk` waits wherever a cell on the way, or the standing cell, is booked, and the solver commits the wait as part of the plan, so no skip is logged. These are blamed on the pallet the robot picks next, with the reason **planned wait**. This is an inference, not something the log records. A one-off check while writing this (not kept, so its numbers aren't quoted here) found these waits mostly in long runs that end when the robot walks on and picks.

## The ten pallets behind the most idle time

Rank is the SKU's place by total demand over the run, out of 100. Rows are the shelf rows 0 to 4 from the top; "wall L" is the left side wall. Columns run from 0 to 59, with shelf columns 3 to 56.

| Pallet | SKU | Rank | Row | Column | Idle timesteps | Share | Cumulative |
|---:|---:|---:|---|---:|---:|---:|---:|
| 187 | 34 | 38 | wall L | 0 | 314 | 11.5% | 11.5% |
| 89 | 0 | 1 | 2 | 4 | 232 | 8.5% | 20.0% |
| 3 | 7 | 8 | 1 | 52 | 152 | 5.6% | 25.6% |
| 215 | 3 | 4 | 2 | 3 | 135 | 5.0% | 30.6% |
| 26 | 0 | 1 | 0 | 4 | 113 | 4.1% | 34.7% |
| 38 | 4 | 5 | 1 | 55 | 107 | 3.9% | 38.7% |
| 11 | 10 | 11 | 2 | 7 | 100 | 3.7% | 42.3% |
| 120 | 4 | 5 | 3 | 55 | 96 | 3.5% | 45.9% |
| 110 | 6 | 7 | 1 | 56 | 87 | 3.2% | 49.0% |
| 212 | 2 | 3 | 3 | 54 | 75 | 2.8% | 51.8% |

Total: 2,724 idle timesteps (3.07 per order over 888 orders). Every one of them has a pallet to blame.

## The ten pallets behind the most backtracking

| Pallet | SKU | Rank | Row | Column | Moves | Share | Cumulative |
|---:|---:|---:|---|---:|---:|---:|---:|
| 80 | 5 | 6 | 1 | 53 | 338 | 12.1% | 12.1% |
| 26 | 0 | 1 | 0 | 4 | 309 | 11.1% | 23.2% |
| 3 | 7 | 8 | 1 | 52 | 229 | 8.2% | 31.4% |
| 82 | 5 | 6 | 3 | 53 | 215 | 7.7% | 39.1% |
| 38 | 4 | 5 | 1 | 55 | 213 | 7.6% | 46.7% |
| 89 | 0 | 1 | 2 | 4 | 127 | 4.6% | 51.3% |
| 43 | 1 | 2 | 2 | 5 | 123 | 4.4% | 55.7% |
| 150 | 2 | 3 | 1 | 54 | 119 | 4.3% | 59.9% |
| 120 | 4 | 5 | 3 | 55 | 113 | 4.0% | 64.0% |
| 106 | 7 | 8 | 3 | 52 | 108 | 3.9% | 67.9% |

Total: 2,791 backward and retrace moves. The 888 "first" moves are left out; with them, the total is `measure`'s 3,679. 108 moves (3.9%) have nothing to blame.

All ten pallets belong to the eight busiest SKUs and stand within four columns of a lane end: columns 3 to 5 on the left, 52 to 55 on the right. That is where the row lean puts the busiest SKUs on purpose (fleet README, "The row lean").

## Why the stops were skipped

| Reason | Skip events | Episodes | Idle blamed | Backtracking blamed |
|---|---:|---:|---:|---:|
| empty | 138 | 4 | 312 | 39 |
| away (being refilled) | 466 | 32 | 856 | 848 |
| booked (standing cell) | 291 | 111 | 249 | 1,796 |
| planned wait (no skip logged) | 0 | 0 | 1,307 | 0 |
| nothing to blame | 0 | 0 | 0 | 108 |
| **all** | **895** | **147** | **2,724** | **2,791** |

A skip event is one logged skip. An episode is one picker skipping one pallet until it next picks from it, however many times it retried in between. Three of the 147 episodes are at wall pallets.

- **Booked** is the most common episode (111 of 147) and causes 64% of the backtracking (1,796 of 2,791). In 67 of the 111 booked episodes, the runner (robot 4) stood on the picker's standing cell within 30 timesteps of the skip. In the other 44, no robot did: the booking was further ahead, or the route was blocked rather than the cell. No other picker ever held the cell, as expected, since each picker has its own lane.
- **Away** causes 31% of the idle time (856) and 30% of the backtracking (848), from only 32 episodes.
- **Empty** is rare (4 episodes) but long. It includes the wall pallet 187 (SKU 34, the only pallet of its SKU), which accounts for 314 idle timesteps. The script doesn't split those 314 timesteps by reason, so it doesn't show which of the three wall episodes they come from.
- **Planned waits** are 48% of all idle time (1,307 of 2,724): pickers standing in their lane until a booked cell on the way clears.

## Over the run

The run is 37,106 timesteps; each tenth is about 3,711. "Orders" is the number of "first" moves in the tenth, which is one per order the pickers fulfilled.

| Tenth | Idle | Backward | Retrace | Orders | Idle per order |
|---:|---:|---:|---:|---:|---:|
| 1 | 5 | 5 | 6 | 39 | 0.1 |
| 2 | 93 | 17 | 18 | 127 | 0.7 |
| 3 | 233 | 112 | 114 | 114 | 2.0 |
| 4 | 203 | 129 | 131 | 104 | 2.0 |
| 5 | 341 | 167 | 169 | 94 | 3.6 |
| 6 | 327 | 34 | 34 | 92 | 3.6 |
| 7 | 224 | 214 | 218 | 86 | 2.6 |
| 8 | 331 | 298 | 260 | 80 | 4.1 |
| 9 | 529 | 241 | 290 | 79 | 6.7 |
| 10 | 438 | 167 | 167 | 73 | 6.0 |

The waiting grows as the run goes on. The second half has 1,849 of the 2,724 idle timesteps (327 + 224 + 331 + 529 + 438) and 1,923 of the 2,791 backtracking moves (34 + 34 + 214 + 218 + 298 + 260 + 241 + 290 + 167 + 167), while the pickers fulfil fewer orders per tenth (410 in the second half against 478 in the first, from the Orders column). The first tenth is mostly setup.

## Is it concentrated enough to fix with a few pallets?

**For backtracking, the pallets are few but the cause isn't the pallets.** Six pallets cause half of it and fifteen cause 80%; by SKU, four SKUs cause half. Those pallets hold the busiest SKUs at the lane ends, and what sends pickers back for them is mostly a booked standing cell, often booked by the runner. Moving the pallets would probably move the conflict with them, and duplicating them isn't free: the layout already uses all 240 pallets (fleet README). We did not test this. If anything, the target is where the runner stands and enters a lane, not where the pallets are. **Idle time is less concentrated.** Ten pallets cause half of it and 31 cause 80%, and half of it is planned waiting in routes, which no pallet move obviously removes. The one clear single target is the wall pallet for SKU 34 (11.5% of idle time). **The prize is small either way.** Idle plus real backtracking is 2,724 + 2,791 = 5,515 picker-timesteps, or about 1,379 per picker: 3.7% of 37,106, and that is only if every one of them came off the end of the run. That fits the README's view that walking, not waiting, is the largest cost left. Two sanity checks:
- `fleet.analysis.lanes.measure`'s backtracking line overstates the true figure by one move per order.
- The numbers above are for one run, seed 471. The seed analysis ([`01-what-makes-a-good-seed.md`](01-what-makes-a-good-seed.md)) found that over 100 seeds, backtracking and idle waits are what most separate good runs from bad ones. So the causes measured here are the ones that vary, but a pallet ranked here may well not rank in another seed's run. That analysis uses `fleet.analysis.lanes.measure`'s backtracking figure, whose extra move per order is the same in every run, so its comparisons between seeds still hold.

## Full output of the analysis

```
score 37106; 940 skip events logged; solution -> solutions/waiting-analysis.txt
identical to solutions/lanes-2222_37106.txt: True

lanes.measure: 888 orders by robots 0-3; idle 2724 (3.07/order)
               backtracking 3679 (4.14/order)
this replay:   idle 2724, backtracking 3679; match: True
               not counted by measure: 343 idle timesteps after a picker's last fulfill

backtracking by kind: {'first': 888, 'backward': 1384, 'retrace': 1407}
  backward and retrace moves, with and without a skipped stop to blame: {('backward', 'unblamed'): 54, ('retrace', 'unblamed'): 54, ('backward', 'blamed'): 1330, ('retrace', 'blamed'): 1353}

pallets blamed for the most idle timesteps (total 2724)
 pallet  SKU  rank     row  col  count   share    cum.
    187   34    38  wall L    0    314   11.5%   11.5%
     89    0     1       2    4    232    8.5%   20.0%
      3    7     8       1   52    152    5.6%   25.6%
    215    3     4       2    3    135    5.0%   30.6%
     26    0     1       0    4    113    4.1%   34.7%
     38    4     5       1   55    107    3.9%   38.7%
     11   10    11       2    7    100    3.7%   42.3%
    120    4     5       3   55     96    3.5%   45.9%
    110    6     7       1   56     87    3.2%   49.0%
    212    2     3       3   54     75    2.8%   51.8%

pallets blamed for the most backtracking moves (backward + retrace) (total 2791)
 pallet  SKU  rank     row  col  count   share    cum.
     80    5     6       1   53    338   12.1%   12.1%
     26    0     1       0    4    309   11.1%   23.2%
      3    7     8       1   52    229    8.2%   31.4%
     82    5     6       3   53    215    7.7%   39.1%
     38    4     5       1   55    213    7.6%   46.7%
     89    0     1       2    4    127    4.6%   51.3%
     43    1     2       2    5    123    4.4%   55.7%
    150    2     3       1   54    119    4.3%   59.9%
    120    4     5       3   55    113    4.0%   64.0%
    106    7     8       3   52    108    3.9%   67.9%
   none                            108    3.9%

concentration ('none' excluded from the counts but not from the totals)
idle: 94 pallets involved; top 5/10/20 hold 34.7% / 51.8% / 67.5%; 50% needs 10 pallets, 80% needs 31
backtracking: 46 pallets involved; top 5/10/20 hold 46.7% / 67.9% / 86.7%; 50% needs 6 pallets, 80% needs 15
idle, by SKU: 67 SKUs involved; top 5/10/20 hold 43.8% / 61.3% / 77.0%; 50% needs 7 SKUs, 80% needs 23
backtracking, by SKU: 32 SKUs involved; top 5/10/20 hold 63.9% / 79.4% / 92.4%; 50% needs 4 SKUs, 80% needs 11

skipped stops by reason (robots 0-3)
reason         events  episodes  idle blamed  backtracking blamed
empty             138         4          312                   39
away              466        32          856                  848
booked            291       111          249                 1796
planned wait        0         0         1307                    0
none                0         0            0                  108
all               895       147         2724                 2791   (3 episodes at wall pallets)

'booked' episodes, by the other robots on the standing cell within 30 timesteps
  robot 4      67
  nobody       44

over the run, in tenths of 37106 timesteps
tenth   idle  backward  retrace  first
    1      5         5        6     39
    2     93        17       18    127
    3    233       112      114    114
    4    203       129      131    104
    5    341       167      169     94
    6    327        34       34     92
    7    224       214      218     86
    8    331       298      260     80
    9    529       241      290     79
   10    438       167      167     73
```
