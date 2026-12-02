"""Compare two tunings fairly: the same seeds for both, and the difference with its standard error.

    PYTHONPATH=src python3 -m fleet.analysis.paired '{}' '{"wait_for_cell": 0}' --seeds 16

One run proves nothing: the seed alone moves the score by about 250 timesteps either way.
Each argument is a JSON object of `Tuning` fields to change from the defaults; the first is
the baseline. Sixteen seeds resolve a difference of about 100 timesteps, 48 about 40.
"""

from __future__ import annotations

import argparse
import json
import statistics
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from fleet.lanes import Solver, Tuning, pretend
from warehouse import load_worklist


def score(job: tuple[dict, int]) -> int | None:
    changes, seed = job
    if "haul_keys" in changes:
        changes = {**changes, "haul_keys": tuple(changes["haul_keys"])}
    solver = Solver(load_worklist("worklists/BIG_ORDER.txt"), replace(Tuning(), seed=seed, **changes))
    try:
        solver.solve(give_up_at=45000)
    except RuntimeError:  # stuck, or far too slow to matter
        return None
    return solver.done_at


def marker(text: str) -> str:
    """A warning for a variant that bends the rules (lanes.EXPERIMENT_ONLY): its score isn't real."""
    changes = json.loads(text)
    changes.pop("haul_keys", None)
    what = pretend(replace(Tuning(), **changes))
    return f"  [PRETEND WORLD, {what}: not a legal solution]" if what else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.paired", description=__doc__.splitlines()[0])
    parser.add_argument("baseline", help="JSON of Tuning fields for the baseline, e.g. '{}'")
    parser.add_argument("variants", nargs="+", help="JSON of Tuning fields for each variant")
    parser.add_argument("--seeds", type=int, default=16)
    parser.add_argument("--first-seed", type=int, default=100)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)

    seeds = range(args.first_seed, args.first_seed + args.seeds)
    tunings = [json.loads(text) for text in (args.baseline, *args.variants)]
    with ProcessPoolExecutor(args.workers) as pool:
        results = [list(pool.map(score, [(tuning, seed) for seed in seeds])) for tuning in tunings]
    base = results[0]
    print(f"baseline: mean {statistics.mean(s for s in base if s):.0f}, best {min(s for s in base if s)}")
    for text, scores in zip(args.variants, results[1:], strict=True):
        pairs = [(a, b) for a, b in zip(base, scores, strict=True) if a and b]
        diffs = [b - a for a, b in pairs]
        error = statistics.stdev(diffs) / len(diffs) ** 0.5 if len(diffs) > 1 else 0.0
        better = sum(d < 0 for d in diffs)
        mean, best = statistics.mean(b for _, b in pairs), min(b for _, b in pairs)
        print(
            f"{statistics.mean(diffs):+6.0f} (std err {error:3.0f}), better in {better} of {len(diffs)}, "
            f"mean {mean:.0f}, best {best}, failed {scores.count(None)}: {text}{marker(text)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
