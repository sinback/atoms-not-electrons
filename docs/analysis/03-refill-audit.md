# Refill audit: how full are pallets when taken, and how long are they away?

Issue: sinback/atoms-not-electrons#32. Run: the default tuning, score **37,106**, **271 refills in 123 trips**.

## How the numbers were made

`fleet/lanes.py` now keeps a refill log (`Solver.logs.refills`): one `Refill` record per pallet put back, with its trip, SKU, slot, stock and capacity when docked, the timestep it was docked, the timestep it was pickable again (`ready_at`), whether it was the trip's main target or a companion, and whether a picker had already found it too low to pick from (`Solver.starved`). Nothing in the solver reads the log. The solution file is byte-for-byte unchanged (SHA-256 `0feb595e…cab046` before and after), and `tests/test_fleet.py` now also checks that the log holds `refills` records across `trip_count` trips.

```bash
PYTHONPATH=src python3 -m fleet                                                      # 37106 timesteps, 271 refills in 123 trips, ...
PYTHONPATH=src python3 -m fleet.analysis.lanes.refill_audit --solution solutions/refill_audit.txt   # every table below except the last
PYTHONPATH=src python3 -m fleet.analysis.lanes.refill_audit --sweep                        # the last table (35 runs, about 3 minutes on 4 cores)
```

The stock logged for each pallet is cross-checked independently: capacity minus the `pick` lines at its slot since it last came back equals the logged stock for **all 271 refills** (the script's last line).

## Trips

| pallets carried | trips | pallets |
|---|---|---|
| 1 | 44 | 44 |
| 2 | 10 | 20 |
| 3 | 69 | 207 |
| **all** | **123** | **271** |

The counts match `python3 -m fleet`. No trip was abandoned outright. In one trip the main target was dropped after `collect_tries` failed attempts, so only its companions came back; that is why there are 122 main targets for 123 trips. Of the 44 one-pallet trips, 32 are row 0 and 6 are wall pallets, which never take companions (`Solver._companions`), and 6 are from rows 1 to 4 (the script's "per row" line). Rows 1 to 4 sent 69 three-pallet trips, 10 two-pallet trips and those 6 single ones.

## How full was it when taken?

Stock as a share of capacity at the moment the runner docked it:

| | under 5% | 5 to 20% | 20 to 40% | 40% or more | refills |
|---|---|---|---|---|---|
| main target | 56 (46%) | 63 (52%) | 3 (2%) | 0 | 122 |
| companion | 37 (25%) | 75 (50%) | 37 (25%) | 0 | 149 |
| all | 93 (34%) | 138 (51%) | 40 (15%) | 0 | 271 |

Median fill: main targets 5.2%, companions 10.8%. The highest is 29.7%, just under `companion_below` = 0.2975, which caps it.

## Stock thrown back

The pallets held **4,305 units** when taken, **26.2 pallet-loads** (main targets 7.6, companions 18.6). That is the capacity the refills threw away: in principle about 26 refills' worth.

A second way to see it. Per SKU, the fewest refills any solver could make is `ceil(total demand / capacity) - pallets`; summed, **212**. This run made 271, **59 more**. By conservation (per SKU, everything supplied went to an order, came back on a refilled pallet, or is still on the shelf at the end) those 59 split exactly into:

- **26.2** thrown back at refill time (above), and
- **32.8** left on the shelves at the end beyond what the floor would leave. Of the 102 pallets that were refilled at least once, the median used 47% of its last refill by the end; 53 used under half, and 45 of those came back after timestep 30,000.

So more of the excess is late refills that were never drained than stock thrown back early. The leftovers are near-impossible to avoid without knowing the future order stream exactly, and both are cheap: refilling as a whole is worth about 3% of the score (STORYTELLING, "The tanker we didn't build").

## Time away

From docking to pickable again, in timesteps:

| pallets on the trip | pallets | median | 90th percentile | max | mean |
|---|---|---|---|---|---|
| 1 | 44 | 82 | 102 | 188 | 87 |
| 2 | 20 | 72 | 153 | 186 | 89 |
| 3 | 207 | 97 | 143 | 189 | 101 |
| all | 271 | 91 | 137 | 189 | 98 |

By role: main targets median 76, 90th percentile 90; companions median 112, 90th percentile 153. The main target is collected last and put back first, so this is the design doing what it says. In all, pallets spent 26,489 pallet-timesteps away: on average 0.71 of the 240 pallets is away at any moment.

**Pickers almost never waited on a refill.** Only 3 of the 271 refilled pallets (all main targets, no companions) had been found too low to pick from by a picker before they were back.

## Refills per row

| row | y | refills | of which companions | pallets | refills per pallet |
|---|---|---|---|---|---|
| 0 | 0 | 32 | 0 | 45 | 0.71 |
| 1 | 3 | 65 | 43 | 50 | 1.30 |
| 2 | 6 | 82 | 52 | 45 | 1.82 |
| 3 | 9 | 56 | 36 | 50 | 1.12 |
| 4 | 12 | 30 | 18 | 45 | 0.67 |
| wall | | 6 | 0 | 5 | |

Rows 0 and 4 serve one lane each and rows 1 to 3 serve two, so the outer rows drain at about half the rate. Row 2 holds the "triple" SKUs (the busiest) and serves two lanes.

## The ten most refilled SKUs

| SKU | refills | fewest possible | pallets | capacity | total demand | rows | median fill when taken |
|---|---|---|---|---|---|---|---|
| 0 | 40 | 34 | 3 | 212 | 7824 | 0, 2, 4 | 10% |
| 1 | 27 | 23 | 3 | 179 | 4585 | 0, 2, 4 | 10% |
| 4 | 19 | 17 | 2 | 118 | 2143 | 1, 3 | 9% |
| 2 | 12 | 11 | 2 | 268 | 3264 | 1, 3 | 6% |
| 3 | 12 | 9 | 3 | 228 | 2625 | 0, 2, 4 | 15% |
| 6 | 12 | 10 | 2 | 140 | 1675 | 1, 3 | 7% |
| 18 | 10 | 7 | 3 | 80 | 774 | 0, 2, 4 | 19% |
| 5 | 9 | 8 | 2 | 196 | 1842 | 1, 3 | 5% |
| 10 | 8 | 6 | 3 | 135 | 1163 | 0, 2, 4 | 9% |
| 21 | 7 | 6 | 2 | 91 | 663 | 1, 3 | 4% |

SKU 0 alone is 40 refills, 15% of the total, and 6 above its floor.

## Thresholds: changed one at a time, over five seeds

`--sweep` reruns the whole solver with one threshold changed and everything else at its default, for seeds 471 (the default) and 1 to 4. Means over the five seeds; "seed 471" is that one run. All 35 runs finished. "Found too low" is refilled pallets a picker had found too low to pick from before they were back; "idle" is from `fleet.analysis.lanes.measure`.

| change | score (mean) | seed 471 | trips | refills | pallet-loads thrown back | found too low | idle per order |
|---|---|---|---|---|---|---|---|
| companion_below = 0 (no companions) | 41,876 | 42,150 | 259 | 259 | 7.5 | 59 | 10.2 |
| companion_below = 0.15 | 37,739 | 37,842 | 134 | 267 | 19.2 | 2 | 3.1 |
| **companion_below = 0.2975 (default)** | **37,623** | **37,106** | 123 | 270 | 24.0 | 3 | 3.5 |
| companion_below = 0.45 | 37,986 | 38,359 | 120 | 274 | 26.5 | 4 | 3.5 |
| companion_below = 0.6 | 37,909 | 37,881 | 119 | 275 | 27.5 | 4 | 3.7 |
| urgent = 0.0108 (half) | 38,232 | 38,040 | 118 | 264 | 13.9 | 23 | 4.9 |
| urgent = 0.0432 (double) | 38,237 | 38,606 | 145 | 292 | 50.7 | 1 | 3.4 |

How big is the noise? Per-seed scores (the sweep's per-run lines) spread over 400 to 850 timesteps within one setting. At the default, seeds 1 to 4 score 37,513 to 38,192 (mean 37,753); 37,106 is seed 471's outlier, as the issue says (over seeds 1 to 100 the mean is 37,912: see [`01-what-makes-a-good-seed.md`](01-what-makes-a-good-seed.md)). So differences of a few hundred between rows are within the noise.

## Are companions taken too early?

**No, not in a way that costs anything we could measure.** Companions are taken fuller than main targets (median 10.8% against 5.2%, a quarter of them at 20 to 40%), and they account for 18.6 of the 26.2 pallet-loads thrown back and for the longest times away (median 112 timesteps). But no picker was left waiting on one, and the sweep shows the cost buys a lot: with no companions the runner makes twice the trips (259), pickers find 59 pallets too low, idle time per order triples, and the score is about 4,250 worse. Between 0.15 and 0.6 the threshold trades trips against thrown-back stock (134 trips and 19.2 loads at 0.15, 119 trips and 27.5 loads at 0.6) with no score change we can tell from noise. Raising `companion_below` cuts at most 4 trips, and taking fewer companions adds trips rather than cutting them. `urgent` is tighter: halving it cuts 5 trips but leaves 23 pallets found too low and pickers idle 4.9 timesteps per order (from 3.5), costing about 600; doubling it adds 22 trips and doubles the stock thrown back, for a similar loss. So **a different threshold would not plausibly cut trips without making pickers wait**: the default sits near the bottom of a flat valley, and the trip count is not what limits the score.

What does stand out is smaller than the question assumed. Of the 59 refills above the floor, more come from late refills that are never drained (32.8 loads) than from stock thrown back (26.2). Refilling as a whole is worth about 3% of the score, so neither is a big lever; if we chase refills at all, the place is the end of the run (45 last refills, under half used, came back after timestep 30,000), not the companion threshold.
