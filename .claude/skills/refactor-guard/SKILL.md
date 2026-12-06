---
name: refactor-guard
description: Prove a change that should not alter behavior really leaves every solution file byte-identical. Use before and after any refactor, cleanup or deletion in naive/, fleet/ or src/warehouse/, and whenever a PR claims "no behavior change".
---

# Refactor guard

`python3 -m warehouse.golden` runs named cases (a solver plus its settings), hashes each solution file (SHA-256 of the text, the unit of identity: two runs can tie on score and still differ), and compares. Nothing is written to `solutions/`, and nothing contacts the testbench's server.

## The command for a refactor

```bash
PYTHONPATH=src python3 -m warehouse.golden compare --base origin/main
```

It runs the cases at `origin/main` in a temporary `git worktree` and in your working tree, and prints one row per case:

| Status | Meaning |
|---|---|
| `SAME` | identical solution text, score, follows and swaps |
| `DIFFERENT` | the file changed. Exit code 1 |
| `UNBUILDABLE` | the case can't be built on one side, e.g. you removed the knob it sets. Reported, not fatal: check it was on purpose |

Paste the table into the PR. Narrow it with `--only 'rings-*' 'naive-*'` (globs) or `--tier fast` (cases under about 5 s). Add `--referee` to also score every file with `node vendor/ti-testbench/cli.mjs` and our simulator.

## When a row is DIFFERENT

```bash
PYTHONPATH=src python3 -m warehouse.golden diff CASE_NAME --base origin/main
```

prints the first timestep where the two files diverge, with a few lines either side. If the change was meant to alter behavior, say so in the PR and re-record (below); if not, that line is where to look.

## Finding code a deletion would make dead

```bash
PYTHONPATH=src python3 -m warehouse.golden compare --base origin/main --only 'naive-*' --coverage naive/milk_run.py
```

lists the lines of that file that none of the selected cases execute.

## Checking and recording

- `check [--only GLOB ...] [--tier fast|full] [--referee]` compares against `golden/manifest.json`. The fast tier runs in the default `pytest`; the full tier with `FLEET_FULL=1` and in the scheduled CI job.
- `record [--only GLOB ...]` rewrites manifest entries. Only record when a behavior change is intended, and say so in the commit message. Never record to make a failing check go green without knowing why it differed.
- A case that isn't deterministic is a bug worth its own issue; don't tolerate it in the tool.

## Adding a case

Cases live next to the solvers, in `naive/golden_cases.py` (and `fleet/golden_cases.py` once the fleet solvers are on `main`). A case is `Case(name, build, tier, worklist)`, where `build` is a picklable zero-argument callable (a module-level function or `functools.partial`) returning `(solution_text, score)`. Record the solver's own `score()`, not `done_at`. Name submission rows `submission-N-...` and unuploaded ones `unuploaded-SCORE`.
