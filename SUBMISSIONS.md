# Leaderboard submissions

Every solution file uploaded to the leaderboard, in order, and whether it relied on anything the written rules arguably forbid. sinback uploads; nothing in this repository contacts the testbench's server.

## Why this file exists

The official testbench accepts three things that `PROJECT_INSTRUCTIONS.md` rule 4 ("no two entities can occupy the same cell") seems to forbid. They are documented, with tests, in [`vendor/ti-testbench/README.md`](vendor/ti-testbench/README.md), "Validator gaps". One of them is the **head-on swap**: two adjacent robots trade cells in one timestep, passing through each other.

Until 2026-12-01 our solvers could not produce any of them, by construction. On that day sinback decided that later submissions may use head-on swaps: it isn't clear whether the referee's behavior is a bug or intended, and the goal is leaderboard position. The decision comes with a commitment to say so, here and to Tutor Intelligence, for every submission that does.

The other two gaps (two dragged pallets landing in one cell; a robot and another robot's dragged pallet landing in one cell) are still never used.

## How the counts are made

```bash
PYTHONPATH=src python3 -m fleet.measure SOLUTION_FILE
```

reads the solution file alone and prints two numbers:

- **follows**: a robot steps into a cell that another robot leaves in the same timestep, going elsewhere. The rules allow this ("trains").
- **head-on swaps**: two robots trade cells. This is the gap.

## The record

| # | Score | Rank reported after upload | What it was | Reproduce from | Head-on swaps |
|---|---|---|---|---|---|
| 1 | 172,541 | 86 | One robot, "supermarket" shelf at the top (`naive/`) | `main`: `PYTHONPATH=src python3 -m naive supermarket` (golden case `submission-1-supermarket`: `python3 -m warehouse.golden check --only 'submission-*'` checks it reproduces the uploaded file byte for byte) | 0 (one robot moves at a time) |
| 2 | 52,986 | 41 | Five robots, four lanes, one-pallet refill runner | commit `760c728` | 0 (the planner couldn't produce them) |
| 3 | 45,691 | 32 | Plus the three-pallet runner and the order auction | commit `91f04bf` | 0 (same) |
| 4 | 40,797 | 28 | Plus the row lean, cached fields and the first tuning search | commit `097ce9b` | 0 (same) |
| 5 | 38,545 | 24 | A different layout: every lane one cell wide, four chimneys, all five robots picking and fetching their own refills | commit `e47f05f`, `FLEET_NARROW=1 python3 -m fleet --tuning '{"swaps": true, "seed": 3}'` | **165** (and 422 follows) |
| 6 | 36,096 | 20 | Back to wide lanes (as in the 37,106 file below), with the fifth robot picking between refills, pickers that wait once for a busy standing cell, and a new strategy for setup | commit `8b48380`, `python3 -m fleet` with default settings | 0 (188 follows) |
| 7 | 33,190 | 15 | A different layout again: two rings of pallets side by side, two cells apart, every robot walking a ring one lap per order and refilling at the bottom of its lap (`fleet/rings.py`). Seed 11, then twenty minutes of checkpoint search | commit `607f547` on `feat/rings`: `Tuning(rings=2, seed=11, nudges=...)` with the plan in STORYTELLING, "The number we stop at for now" | 0 (144 follows) |

### Notes on submission 5

- **It is the first submission that uses head-on swaps.** In a lane one cell wide, two robots can only get past each other by trading places. `fleet.measure` counts 165 of them in the file; the referee accepted it at 38,545, and our own simulator accepts it only in its `--allow-swaps` mode.
- **It was not our best score at the time.** We held a 37,106 solution with wide lanes and no swaps (see below). sinback chose to upload this one because it is a genuinely different strategy, it improved on the leaderboard entry, and anyone replaying the submissions can see the change of approach. Uploaded 2026-12-01.
- After it, the best score visible to us on the board was 37,175, at #22.

### Notes on submission 6

- **No head-on swaps.** It returns to two-cell lanes, where no two robots need to trade places. `fleet.measure` counts 188 follows and 0 swaps.
- **What is new since the last wide-lane file:** setup is planned differently. Pallets that ride together on one haul are chosen by where their slots are, a side pallet is delivered by stepping into the empty slot beside its own, far rows are filled first, and the order of hauls was searched on setup length alone. Setup ends at timestep 1,794 instead of 2,218. See STORYTELLING, "Setup as its own problem".
- Uploaded 2026-12-02. After it, sinback was #20; the scores visible above were 35,600 at #19 and 35,055 at #18. sinback noted that the board had moved since submission 5: other applicants are improving at about the same rate.

### Notes on submission 7

- **No head-on swaps.** Traffic in a ring is one-way, so no two robots need to trade places. `fleet.measure` counts 144 follows and 0 swaps, and both of our referee engines accept the file.
- **It is the third strategy uploaded,** after the lanes and the one-cell lanes. STORYTELLING, from "A comb instead of lanes" to "The number we stop at for now", says how it was reached; `fleet/analysis/ring_seeds.py` gives the solver's spread without the seed choice or the search (mean 33,803 over 64 seeds, standard deviation 148).
- **Two things we mean to tell Tutor Intelligence about it.** One slot in each ring can never be refilled; the Big Order doesn't need it and a longer order list would (STORYTELLING, "Known gap"). And the referee can lose track of a dragged pallet, which we had to plan round (`docs/notes/referee-loses-a-pallet.md`).
- Uploaded 2026-12-02, the third day of work (30 November, 1 and 2 December). After it, sinback was #15, and doesn't plan to keep checking how the board moves.


"The planner couldn't produce them": until the `swaps` switch was added, a robot could only enter a cell that was empty both before and after its move, which rules out trading places. For the 37,106 solution, the newest built that way, the counter confirms it: 145 follows, 0 head-on swaps.

## Not uploaded, for reference

| Score | What it was | Head-on swaps |
|---|---|---|
| 33,396 | Two rings of pallets side by side, two cells apart, every robot walking a ring one lap per order (`fleet/rings.py`, branch `feat/rings`): seed 3, then the checkpoint search. Reproduce: `Tuning(rings=2, seed=3, nudges=...)` with the nudges in STORYTELLING, "The rings one column closer" | 0 (178 follows) |
| 33,559 | The same before the checkpoint search: `python3 -m fleet.rings --rings 2 --seed 3` | 0 (217 follows) |
| 35,985 | The conclusion of the lanes design: the submission 6 run improved by checkpoint search (`fleet/checkpoint.py`), which goes back to a saved moment in the run, makes one decision differently, re-runs only the rest and keeps it if it finishes sooner. Four such decisions, all after timestep 32,000. Reproduce with `python3 -m fleet` at default settings (commit after `2c0bd5f`); the file is `solutions/lanes-2222_35985.txt` | 0 (189 follows) |
| 36,010 | The submission 6 run, improved by checkpoint search (`fleet/checkpoint.py`): go back to a saved moment in the run, make one decision differently, re-run only the rest, keep it if it finishes sooner. Same layout and strategy; a new way of searching. File `solutions/lanes-2222_36010_checkpoint.txt`, from the first long search (27 minutes, 672 tails tried, 9 kept), commit `d1b4f8e`. The file is valid, but that search saved an incomplete recipe for it (fixed in `4e4037e`), so this exact file cannot be regenerated; a rerun gives an equivalent one | 0 (187 follows) |
| 36,334 | As the 36,533 row, plus a picker waits once for a robot standing on its next standing cell instead of skipping the stop (`python3 -m fleet`, default settings, branch `feat/tuned-36533`). Same strategy tuned further, so by our policy not worth an upload on its own | 0 (173 follows) |
| 36,533 | Wide lanes, the fifth robot picks when nothing needs refilling, setup hauls of up to three pallets, tuned by search (`python3 -m fleet`, default settings, branch `feat/tuned-36533`) | 0 (179 follows) |
| 37,106 | The same before multi-pallet setup hauls | 0 |
| 37,823 | The same with `Tuning.swaps` on, untuned | 113 |

Turning swaps on doesn't help the current design (over four seeds, 37,784 with and 37,755 without): no two robots need to pass in a one-cell space. It is there for layouts with one-cell-wide lanes.

## What merits an upload

The instructions say "Don't spam", so uploads are deliberate. sinback's rule, as of submission 5:

- **A new strategy** is worth uploading if it improves on our leaderboard entry at all, because the replay shows a real change of approach.
- **The same strategy, tuned further,** needs a large improvement to be worth another upload.

Before that rule, the bar was simply a better score (submissions 1 to 4), and for a while "about 35,000 or better".

## Keeping the record honest

Each row that can be rebuilt has a golden case named after it, so a later commit can't silently stop reproducing it (two unuploaded rows below already did, when the rings moved a column east). `python3 -m warehouse.golden check --only 'submission-*' 'unuploaded-*' --referee` re-checks them (`--referee` also scores every file with the referee's engine and our simulator). The cases are in `naive/golden_cases.py` and `fleet/golden_cases.py`. Only submission 1 has one so far: the fleet solvers (rows 2 to 7 and the unuploaded ones) aren't on `main` yet, and their cases follow when they are. Rows that can't be rebuilt exactly, like 36,010 below, will be listed as known exceptions.

## Rules for keeping this file

- Add a row **before** telling sinback a file is ready to upload, with the head-on swap count from `fleet.measure`.
- A file with one or more head-on swaps must say so in the message that hands it over, not only here.
- Never use the other two gaps.
