"""Improve a ring run by checkpoint search (see fleet/checkpoint.py), or just its setup.

    PYTHONPATH=src python3 -m fleet.improve_rings [--seed N] [--setup-only]
        [--minutes 10] [--rounds 2] [--workers 4] [--out FILE]

It starts from the run the settings give (or from the nudges in --out, if that file exists)
and writes the best plan found there as JSON, with its solution file beside it. To replay a
plan, build a solver with `Tuning(nudges=...)`.

With --setup-only a run stops when setup is done and its score is when the last haul ends:
for working on setup alone, at a fraction of the time a whole run takes.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from fleet import checkpoint
from fleet.rings import Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"
BASE = Tuning(rings=2)  # set by `main` before the workers are started, which inherit it


def make(plan: checkpoint.Plan) -> Solver:
    """A fresh solver that will apply these nudges as it runs. Module-level: workers import it."""
    return Solver(load_worklist(WORKLIST), replace(BASE, nudges=tuple(plan)))


def main(argv: list[str] | None = None) -> int:
    global BASE  # noqa: PLW0603  # justification: worker processes are forked after this and read it in `make`
    parser = argparse.ArgumentParser(prog="fleet.improve_rings", description=__doc__.splitlines()[0])
    # Only 2: kept so the commands recorded in STORYTELLING still run.
    parser.add_argument("--rings", type=int, choices=(2,), default=2, help=argparse.SUPPRESS)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--setup-only", action="store_true")
    parser.add_argument("--tuning", default="{}", help="JSON overrides for rings.Tuning")
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--every", type=int, help="timesteps between checkpoints (default 500, or 100 for setup)"
    )
    parser.add_argument(
        "--not-before", type=int, default=0, help="leave everything before this timestep alone"
    )
    parser.add_argument("--search-seed", type=int, default=0)
    parser.add_argument("--out", type=Path, default=Path("solutions/improve_rings.json"))
    args = parser.parse_args(argv)
    BASE = Tuning(rings=args.rings, seed=args.seed, setup_only=args.setup_only, **json.loads(args.tuning))

    plan: checkpoint.Plan = []
    if args.out.exists():  # resume
        plan = [(t, tuple(nudge)) for t, nudge in json.loads(args.out.read_text())["nudges"]]
        print(f"resuming from {len(plan)} nudges in {args.out}")
    result = checkpoint.search(
        make,
        plan,
        minutes=args.minutes,
        rounds=args.rounds,
        workers=args.workers,
        seed=args.search_seed,
        every=args.every or (100 if args.setup_only else 500),
        not_before=args.not_before,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"score": result.score, "nudges": result.plan}))
    kind = "setup" if args.setup_only else "run"
    solution = args.out.with_name(f"rings-{args.rings}-improved-{kind}_{result.score}.txt")
    solution.write_text(result.solution)
    print(f"best {result.score} with {len(result.plan)} nudges -> {args.out} and {solution}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
