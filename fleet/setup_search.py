"""Search for a shorter setup: the hauling of pallets from the racks to the shelf.

    PYTHONPATH=src python3 -m fleet.setup_search [--minutes 10] [--workers 4] [--out solutions/setup.json]

Setup is its own problem. Every pallet's start and slot is known at timestep 0, nothing in it
depends on the orders, and a setup-only run takes about a second and gives one exact number
with no seed in it. So it can be optimised directly, without the noise of a full run.

The solver's setup is greedy: a free robot takes the nearest pallet and whichever others
fit alongside. This search leaves that machinery alone (so every plan it scores is legal)
and nudges its choices: each pallet gets a number that is added to its distance whenever a
robot chooses what to haul. A hill climb changes a few numbers at a time and keeps the
change when setup ends sooner.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

from fleet.lanes import Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"
SAVED = (
    "haul_match",
    "step_in",
    "step_prefer",
    "top_first",
    "sides_first",
    "haul_keys",
)  # the settings a setup plan consists of


def setup_length(tuning: Tuning) -> tuple[int, int] | None:
    """(when the last robot finishes setup, the sum over robots), or None if setup got stuck."""
    solver = Solver(load_worklist(WORKLIST), tuning)
    try:
        solver.solve(setup_only=True, give_up_at=4000)
    except Exception:  # a stuck or crashed plan simply loses
        return None
    return max(solver.fleet.free_at), sum(solver.fleet.free_at)


def mutate(tuning: Tuning, pallets: int, rng: random.Random) -> Tuning:
    keys = list(tuning.haul_keys) or [0.0] * pallets
    for p in rng.sample(range(pallets), rng.choice([1, 1, 2, 3, 5, 8])):
        keys[p] = round(keys[p] + rng.gauss(0, rng.choice([3, 10, 30])), 1)
    changes: dict = {"haul_keys": tuple(keys)}
    if rng.random() < 0.1:
        changes["haul_match"] = max(0.0, round(tuning.haul_match + rng.choice([-0.25, 0.25, 0.5]), 2))
    if rng.random() < 0.1:
        changes["step_prefer"] = max(0.0, tuning.step_prefer + rng.choice([-2.0, -1.0, 1.0, 2.0]))
    if rng.random() < 0.1:
        changes["top_first"] = max(0.0, round(tuning.top_first + rng.choice([-0.5, -0.25, 0.25, 0.5]), 2))
    if rng.random() < 0.1:
        changes["sides_first"] = max(0.0, round(tuning.sides_first + rng.choice([-0.25, 0.25]), 2))
    return replace(tuning, **changes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.setup_search", description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path, default=Path("solutions/setup.json"))
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)

    rng = random.Random(args.seed or time.time_ns())
    pallets = len(load_worklist(WORKLIST).pallets)
    best = replace(Tuning(), haul_match=1.0, step_in=True, top_first=1.0)
    if args.out.exists():  # resume
        saved = json.loads(args.out.read_text())
        best = replace(best, **{name: saved[name] for name in SAVED if name in saved})
        best = replace(best, haul_keys=tuple(saved["haul_keys"]))
    best_score = setup_length(best)
    print(f"start: setup ends at {best_score[0]} (sum over robots {best_score[1]})", flush=True)
    deadline = time.time() + 60 * args.minutes
    trials = 0
    with ProcessPoolExecutor(args.workers) as pool:
        while time.time() < deadline:
            batch = [mutate(best, pallets, rng) for _ in range(args.workers * 4)]
            for tuning, result in zip(batch, pool.map(setup_length, batch), strict=True):
                trials += 1
                if result is not None and result <= best_score:
                    if result < best_score:
                        print(f"trial {trials}: setup ends at {result[0]} (sum {result[1]})", flush=True)
                    best, best_score = tuning, result
            args.out.parent.mkdir(parents=True, exist_ok=True)
            found = {name: getattr(best, name) for name in SAVED}
            args.out.write_text(json.dumps({"setup": best_score, **found}))
    print(f"best after {trials} trials: setup ends at {best_score[0]} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
