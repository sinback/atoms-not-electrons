"""Search the solver's tuning for a lower score.

    PYTHONPATH=src python3 -m fleet.search [--minutes 30] [--workers 4] [--log solutions/search.jsonl]

A simple hill climb with restarts from the best so far: each trial copies the best tuning
found, changes one to three of its numbers at random, runs the whole solver, and keeps the
result if it scores lower. Every trial is appended to the log (one JSON object per line),
so a search can be stopped and resumed, and its history inspected.

The score here is the solver's own count. Before believing a winner, write its solution
file (`python3 -m fleet --tuning '...'`) and have the referee score it.

There is one worklist, so fitting it as tightly as possible is the point, not a hazard.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

from fleet.lanes import Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"

# How each number may change: ("scale", low, high) multiplies it by a random factor and
# clamps; ("step", low, high) adds -1 or +1 (or +-0.5 for the leans); ("choice", options).
MOVES = {
    "blocked": ("scale", 0.5, 200.0),
    "drain": ("scale", 0.0, 50.0),
    "jitter": ("choice", [0.0, 0.01, 0.05, 0.2, 1.0]),
    "seed": ("choice", list(range(1, 1000))),
    "companion_below": ("scale", 0.05, 0.9),
    "urgent": ("scale", 0.0005, 0.05),
    "enough": ("scale", 0.3, 1.5),
    "lean_left": ("lean", 1.5, 27.0),
    "lean_right": ("lean", 1.5, 27.0),
    "collect_tries": ("step", 2, 40),
    "put_back_tries": ("step", 1, 20),
    "nap": ("step", 1, 6),
    "wait_for_cell": ("choice", [0, 1, 2]),
    "float_margin": ("scale", 0.05, 6.0),
    "quick_stops": ("choice", [True, False]),
    "swaps": ("choice", [True, False]),
    "haul_extra": ("choice", [0, 1, 2]),
    "start_sides": (
        "choice",
        ["".join(a + b + c + d) for a in "LR" for b in "LR" for c in "LR" for d in "LR"],
    ),
}


def mutate(tuning: Tuning, rng: random.Random) -> Tuning:
    changes = {}
    for name in rng.sample(sorted(MOVES), rng.choice([1, 1, 2, 3])):
        kind, *spec = MOVES[name]
        value = getattr(tuning, name)
        if kind == "scale":
            low, high = spec
            changes[name] = min(high, max(low, (value or 0.05) * rng.choice([0.5, 0.7, 0.85, 1.2, 1.5, 2.0])))
        elif kind == "step":
            low, high = spec
            changes[name] = min(high, max(low, value + rng.choice([-2, -1, 1, 2])))
        elif kind == "lean":
            low, high = spec
            changes[name] = min(high, max(low, value + rng.choice([-2.0, -1.0, 1.0, 2.0, 4.0])))
        else:
            changes[name] = rng.choice(spec[0])
    return replace(tuning, **changes)


def score(trial: tuple[Tuning, int]) -> int | None:
    """The solver's score with this tuning, or None if the run got stuck or can no longer win.

    A run is abandoned once it passes `to_beat` timesteps: it has already lost, and a tuning
    that livelocks would otherwise run for minutes.
    """
    tuning, to_beat = trial
    solver = Solver(load_worklist(WORKLIST), tuning)
    try:
        solver.solve(give_up_at=to_beat)
    except RuntimeError:
        return None
    except Exception as crash:  # a bug in the solver: report it, but don't lose the whole search
        print(f"CRASH {type(crash).__name__}: {crash} with {asdict(tuning)}", file=sys.stderr, flush=True)
        return None
    return solver.score()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.search", description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=30)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--log", type=Path, default=Path("solutions/search.jsonl"))
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)

    rng = random.Random(args.seed or time.time_ns())
    best, best_score = Tuning(), None
    if args.log.exists():  # resume: start from the best trial already logged
        for line in args.log.read_text().splitlines():
            trial = json.loads(line)
            if trial["score"] is not None and (best_score is None or trial["score"] < best_score):
                best, best_score = Tuning(**trial["tuning"]), trial["score"]
    args.log.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + 60 * args.minutes
    trials = 0
    with ProcessPoolExecutor(args.workers) as pool, args.log.open("a") as log:
        if best_score is None:
            best_score = score((best, 10**9))
            log.write(json.dumps({"score": best_score, "tuning": asdict(best)}) + "\n")
            print(f"start: {best_score}", flush=True)
        while time.time() < deadline:
            batch = [mutate(best, rng) for _ in range(args.workers)]
            results = pool.map(score, [(tuning, best_score) for tuning in batch])
            for tuning, result in zip(batch, results, strict=True):
                trials += 1
                log.write(json.dumps({"score": result, "tuning": asdict(tuning)}) + "\n")
                if result is not None and result < best_score:
                    best, best_score = tuning, result
                    print(f"trial {trials}: {best_score}  {json.dumps(asdict(best))}", flush=True)
            log.flush()
    print(f"best after {trials} trials: {best_score}\n{json.dumps(asdict(best))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
