# What distinguishes a good seed from an average one?

Analysis for sinback/atoms-not-electrons#30. The solver on `feat/multi-haul` at commit `05bf352`, run on seeds 1 to 100 with every other tuning value at its default. The seed feeds only the auction's noise (`Tuning.jitter` = 1.0), so the only thing that differs between runs is which waiting order wins each free picker. Everything else follows from that.

## Reproduce

```bash
PYTHONPATH=src python3 -m fleet.analysis.lanes.seeds run --workers 4                     # seeds 1-100, about 7 minutes on 4 cores
PYTHONPATH=src python3 -m fleet.analysis.lanes.seeds run --seeds 471 --workers 1 --log solutions/analysis/seed471.jsonl
PYTHONPATH=src python3 -m fleet.analysis.lanes.seeds report --also solutions/analysis/seed471.jsonl
```

The first two commands write one JSON line per run to `solutions/analysis/` (git-ignored). The third prints every table below. The tables here are its output, unedited. The second command gives the default seed, 471, its own column for comparison; it is not one of the 100.

Where each measurement comes from: the solver's counters (`Solver.stats`: `refills`, `trip_count`, `floated`); `Solver.logs.fulfils`, a record added for this analysis of which robot fulfilled which order from which lane (it is written and never read, and seed 471 still scores 37,106 with it); and `fleet.analysis.lanes.measure` run on the solution text the solver would write. `fleet.analysis.lanes.measure` covers only the four pickers, so the "per picker order" rows leave out the runner's orders.

## The 100 scores

| min | 25% | median | 75% | max | mean | std. dev. |
|---|---|---|---|---|---|---|
| 37,474 | 37,754 | 37,911 | 38,046 | 38,511 | 37,912 | 226 |

- Best 10 seeds: 25, 38, 3, 2, 42, 68, 84, 98, 54, 12
- Worst 10 seeds: 15, 82, 96, 23, 56, 20, 74, 80, 91, 88
- Seed 471, the default: 37,106, which is 3.6 standard deviations below the mean and 368 below the best of these 100.

The issue says an arbitrary seed averages about 37,700. On this commit the mean of 100 seeds is 37,912.

Seed 471 is an outlier, and the comparison isn't quite fair to the other seeds: the other tuning values were found by a search that ran with seed 471, so they are fitted to it. Changing only the seed takes a run out of the tuning it was searched with.

## Measurements, ranked by how strongly they move with the score

Positive r means the measurement is larger in worse (higher-scoring) runs.

| measurement | Pearson r with score | Spearman rank r | best 10 mean | worst 10 mean | seed 471 |
|---|---|---|---|---|---|
| all picker timesteps per order (pick + fulfill + moves + idle) | +0.87 | +0.86 | 156.2 | 158.6 | 154.5 |
| backtracking per picker order | +0.69 | +0.70 | 5.49 | 6.85 | 4.14 |
| moves along the lane per picker order | +0.69 | +0.70 | 57.5 | 58.9 | 56.2 |
| idle per picker order | +0.68 | +0.64 | 3.22 | 4.21 | 3.07 |
| the longest any one robot sat finished at the end | +0.47 | +0.46 | 179.3 | 404.4 | 198.0 |
| refill trips (`solver.trip_count`) | +0.47 | +0.48 | 123.2 | 126.6 | 123.0 |
| timesteps robots sat finished at the end, summed over five | +0.45 | +0.44 | 381.3 | 961.4 | 436.0 |
| pallets per refill trip | -0.41 | -0.41 | 2.20 | 2.16 | 2.20 |
| orders picked by the runner (`solver.floated`) | -0.40 | -0.42 | 109.5 | 107.1 | 112.0 |
| refills (`solver.refills`) | +0.28 | +0.26 | 271.3 | 272.9 | 271.0 |
| mean first pick over the five robots | +0.19 | +0.23 | 2,690.4 | 2,691.1 | 2,690.0 |
| orders handled in the busiest lane (runner's included) | +0.18 | +0.19 | 265.6 | 268.9 | 266.0 |
| busiest minus quietest lane, in orders | +0.16 | +0.15 | 29.3 | 32.7 | 30.0 |
| row switches per picker order | +0.11 | +0.08 | 14.2 | 14.2 | 14.1 |
| corridor moves per picker order | +0.10 | +0.09 | 14.6 | 14.7 | 14.7 |
| orders handled in the quietest lane | -0.06 | -0.06 | 236.3 | 236.2 | 236.0 |
| setup finished: the last robot's first pick | +0.02 | -0.00 | 2,727.1 | 2,727.6 | 2,728.0 |

The top row is close to true by construction: the pickers' time per order is most of the score. The rows below it say which part of that time moves.

## Where the score goes

Each picker's score is its first pick, plus the timesteps from then to its last fulfill, plus the timesteps it sat finished afterwards. Averaging over the four pickers splits every run's score exactly into three parts. `report` asserts that they add up in every run.

| part | Pearson r with score | best 10 mean | worst 10 mean | worst minus best | seed 471 |
|---|---|---|---|---|---|
| setup: mean first pick of the four pickers | +0.18 | 2,692.0 | 2,692.8 | +0.8 | 2,691.5 |
| orders: picker timesteps per order x picker orders / 4 | +0.94 | 34,768.1 | 35,405.0 | +636.9 | 34,305.5 |
| end: mean timesteps a picker sat finished | +0.44 | 83.2 | 229.5 | +146.3 | 109.0 |
| score | | 37,543.3 | 38,327.3 | +784.0 | 37,106 |

Of the orders part's gap: slower orders +541.8, more orders left to the pickers +95.2 (per order 156.2 -> 158.6, orders per picker 222.6 -> 223.2)

How the strongest measurements move with each other (Pearson r over the runs):

| | backtracking per order | idle per order | end wait, worst | trips | floated |
|---|---|---|---|---|---|
| backtracking per order | +1.00 | +0.21 | +0.14 | +0.21 | +0.03 |
| idle per order | +0.21 | +1.00 | +0.26 | +0.22 | -0.15 |
| end wait, worst | +0.14 | +0.26 | +1.00 | +0.30 | +0.06 |
| trips | +0.21 | +0.22 | +0.30 | +1.00 | -0.36 |
| floated | +0.03 | -0.15 | +0.06 | -0.36 | +1.00 |

Moves along the lane minus backtracking, per order: mean 52.04, std. dev. 0.006

## What a good run does differently

Setup, lane balance, row switches and corridor moves don't separate good runs from bad ones. The best ten and the worst ten finish setup within a timestep of each other on average, and row switches and corridor moves per order are the same in the best and worst ten. Between the best ten and the worst ten (784 timesteps apart), about 540 come from the pickers taking 2.4 timesteps longer per order. About 1.4 of that is **backtracking** and about 1.0 is **idle**. In every run the net distance along the lane is the same 52.04 per order, so all the variation in lane moves is backtracking. Another 146 come from a **ragged finish**: in the worst runs a picker sits done for 230 timesteps on average while others work, against 83 in the best runs. The last 95 come from the runner fulfilling a couple fewer orders (it makes a few more refill trips instead). The three effects are only weakly correlated with each other (r between 0.14 and 0.26), so they look like separate sources rather than one underlying "good luck" factor. Seed 471 fits the same pattern, only more so. Its backtracking, 4.14 per order, is far below even the best ten's 5.49, and 1.35 fewer timesteps per order over about 222 orders per picker comes to about 300 timesteps. Its idle is also the lowest, and its runner fulfilled 112 orders. Its finish is ordinary. If we want these effects on purpose, the next questions are why a sweep sometimes doubles back, and whether the last orders can be dealt out so that all four lanes finish together. This analysis doesn't answer either question.
