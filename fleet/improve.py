"""Improve the lanes solver's run by checkpoint search (see fleet/checkpoint.py).

    PYTHONPATH=src python3 -m fleet.improve [--minutes 10] [--rounds 2] [--workers 4] [--out FILE]

Starts from the default tuning (or from the nudges in --out, if that file exists), and writes
the best plan found there as JSON, with its solution file beside it. To make a plan the
default, put its nudges in `Tuning.nudges`.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from fleet import checkpoint
from fleet.lanes import SETUP_PLAN, Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"


def make(plan: checkpoint.Plan) -> Solver:
    """A fresh solver that will apply these nudges as it runs. Module-level: workers import it."""
    return Solver(load_worklist(WORKLIST), replace(Tuning(), nudges=tuple(plan)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.improve", description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--every", type=int, default=500, help="timesteps between checkpoints")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", type=Path, default=Path("solutions/improve.json"))
    args = parser.parse_args(argv)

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
        seed=args.seed,
        every=args.every,
        not_before=SETUP_PLAN["setup"][0],  # setup is optimised separately, by fleet.setup_search
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"score": result.score, "nudges": result.plan}))
    solution = args.out.with_name(f"lanes-improved_{result.score}.txt")
    solution.write_text(result.solution)
    print(f"best {result.score} with {len(result.plan)} nudges -> {args.out} and {solution}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
