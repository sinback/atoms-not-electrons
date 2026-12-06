# Memo: using the checkpoint search with a new solver

Written on 3 December 2026 for whoever builds the next solver design (the comb, or anything
else). You do not need to read `fleet/lanes.py` to use this. The contract and the code are in
`fleet/checkpoint.py`; `tests/test_checkpoint.py` shows the whole thing on a forty-line toy;
`fleet/improve.py` is the twenty lines that connect it to the lanes solver, and is the file
to copy.

## What it is, in three sentences

It keeps one complete run and saves the solver's whole state every 500 timesteps. Then it
goes back to one of those checkpoints, makes a single decision differently (a "nudge"),
re-runs only the rest, and keeps the new ending if it finishes sooner. The result is a short
list of `(timestep, nudge)` pairs that reproduces the run exactly.

It replaces the lottery of trying seeds: instead of changing something global and running
everything again from timestep 0, it changes one thing in one place and pays only for the
tail.

## What your solver must provide

Eight things, listed with their meanings in `fleet/checkpoint.py` (`Checkpointable`) and in
`fleet/README.md`, "Using it with a different solver": `now`, `advance`, `finished`, `score`,
`snapshot`, `restore`, `nudge`, `solution_text`. Plus one module-level function that builds
a fresh solver from a list of nudges and applies each when the clock reaches its timestep.

Design for it from the start. It is much easier than retrofitting:

- **Keep the clock on the solver object**, not in a local variable of the main loop, and
  let the main loop stop at a given timestep and carry on later with no other effect.
- **Be deterministic.** Any randomness must come from a generator stored on the solver, so a
  snapshot captures it.
- **Keep everything that changes during a run on the solver or the `Fleet`.** No module-level
  state, no caches that a restore would leave stale.
- **If you keep `fleet/bookings.py`**, `Fleet.snapshot(now)` and `Fleet.restore(snapshot)` already
  handle the bookings table, the pallets and the action list. Your solver's own `snapshot`
  can then be a deep copy of its other fields (see `Solver.snapshot` in `fleet/lanes.py`,
  six lines).

## Choosing nudges

A nudge is "one decision made differently from here on". They are yours to define. Good
ones are small, local and cheap to describe:

- a robot waits a few timesteps;
- the next task handed out is the second-best choice, not the best;
- a threshold is looser or tighter for a short while;
- two robots plan in the other order once.

Among the nudges the lanes search kept were "the next order handed out is the second
cheapest" and "this robot waits 8 timesteps". A nudge must change the solver's
*state* (a counter, a wake-up time), so that a snapshot taken afterwards carries it.

## How long to run it

Longer than it first looks, and in rounds. From the lanes solver, already tuned, on four
cores (a tail re-run takes about 10 seconds), four rounds of six minutes:

| Round | Best | Tails tried | Kept |
|---|---|---|---|
| start | 36,096 | | |
| 1 | 36,051 | 146 | 3 |
| 2 | 36,013 | 130 | 1 |
| 3 | 36,000 | 156 | 1 |
| 4 | 35,985 | 139 | 4 |

It had not flattened after 24 minutes: the last round kept the most. Each round starts every
worker from the best plan so far, so nudges accumulate (the final plan has four), and a
later nudge can only be found once the earlier ones are in place.

Recommendations:

- **Polishing a result to submit: 30 minutes or more, in rounds of five to ten minutes.**
  Stop after two rounds in a row that keep nothing.
- **A quick look at how much slack a design has: one six-minute round.** Here it found about
  40% of what four rounds found.
- **A new, untuned design: expect it to pay for longer**, and run it early. The lanes run
  had already been through a tuning search. Scale the times by how long one run of your
  solver takes.
- **Always use rounds.** A single long round cannot stack nudges from different workers.
  `python3 -m fleet.improve --minutes 30 --rounds 5`. It resumes from the plan in `--out`.
- An earlier version of this memo said 15 to 20 minutes and "it runs dry". That came from a
  run made before the plan bookkeeping was fixed (see below), in which rounds could not build
  on each other properly.

## Checking a result (do both, every time)

1. **Replay it.** Build a fresh solver from the saved nudge list, run it, and compare the
   solution text with the saved file byte for byte.
2. **Give the file to the referee**: `node vendor/ti-testbench/cli.mjs FILE`.

Both caught real bugs on the first day:

- Restoring a checkpoint left part of an abandoned attempt in the action list, and the
  referee rejected the file. A snapshot must share nothing that is changed later.
- A plan saved after several rounds replayed to the same score but a different file. Nudges
  a solver is *built with* stay scheduled inside it and inside every snapshot, so going back
  to an earlier checkpoint does not undo them; nudges *made during the search* are undone.
  `checkpoint.improve` now keeps the two apart. Test your solver starting from a non-empty
  plan (the toy test does).

## What it does not do

- It does not change the design. On the lanes solver it found 86 timesteps (0.2%). It
  removes bad luck from a run; it does not find a better layout.
- It does not search settings that apply to the whole run (weights, thresholds, the setup
  plan). Use `fleet/search.py` and `fleet/setup_search.py` for those, first, and this last.
- It leaves everything before `not_before` alone. Pass the timestep at which your setup
  phase ends if setup is optimised separately.

## One more instrument worth copying

`fleet/analysis/lanes/paired.py` compares settings on the same seeds and prints each difference
with its standard error. One run proves nothing: in the lanes solver the seed alone moves
the score by about 250 either way. And a finding from PR 36 that applies to any new design:
a setting tuned for the old behaviour can make a new idea look worse than it is, so retune
the settings an idea interacts with before judging it.
