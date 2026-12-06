"""Compare two or more tunings fairly: every variant runs on the same seeds as the baseline.

    PYTHONPATH=src python3 -m fleet.analysis.lanes.paired BASELINE VARIANT... [--seeds N]
        [--first-seed K] [--workers W] [--give-up-at T]

Use it before believing any change of a few hundred timesteps or less. The seed alone moves a
run's score that much, so a single run can't tell a real gain from luck. Each argument is a
JSON object of `fleet.lanes.Tuning` fields changed from the defaults; the first is the
baseline. For each variant it reports the mean difference from the baseline over the shared
seeds, in timesteps, with the standard error of that mean. The mean plus or minus two
standard errors is roughly a 95% interval; the exact multiplier depends on the number of
seeds (2.13 for the default 16, 2.36 for 8, 2.04 for 32). If the interval includes zero, the
change can't yet be told apart from seed-to-seed noise, which is not the same as showing it
does nothing: more seeds shrink the standard error. A difference outside the interval is real
but may still be too small to be worth its code. When many variants are compared against one
baseline, one of them will look good by luck, so check a winner on fresh seeds
(`--first-seed`) before believing it.

It builds `fleet.lanes.Solver`, but the method needs only a seeded solver with a score:
`fleet/analysis/rings/paired.py` does the same for the ring solver.
"""

from __future__ import annotations

import argparse
import json
import statistics
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from fleet.lanes import Solver, Tuning
from warehouse import load_worklist


def score(job: tuple[dict, int, int]) -> int | None:
    changes, seed, give_up_at = job
    if "haul_keys" in changes:
        changes = {**changes, "haul_keys": tuple(changes["haul_keys"])}
    solver = Solver(load_worklist("worklists/BIG_ORDER.txt"), replace(Tuning(), seed=seed, **changes))
    try:
        solver.solve(give_up_at=give_up_at)
    except RuntimeError:  # stuck, or far too slow to matter
        return None
    return solver.done_at


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.lanes.paired", description=__doc__.splitlines()[0])
    parser.add_argument("baseline", help="JSON of Tuning fields for the baseline, e.g. '{}'")
    parser.add_argument("variants", nargs="+", help="JSON of Tuning fields for each variant")
    parser.add_argument("--seeds", type=int, default=16)
    parser.add_argument("--first-seed", type=int, default=100)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--give-up-at",
        type=int,
        default=45000,
        help="abandon a run still going at this timestep and count it as failed (default %(default)s)",
    )
    args = parser.parse_args(argv)

    seeds = range(args.first_seed, args.first_seed + args.seeds)
    tunings = [json.loads(text) for text in (args.baseline, *args.variants)]
    with ProcessPoolExecutor(args.workers) as pool:
        results = [
            list(pool.map(score, [(tuning, seed, args.give_up_at) for seed in seeds])) for tuning in tunings
        ]
    base = results[0]
    finished = [s for s in base if s]
    if not finished:
        print(f"baseline: none of {len(base)} runs finished before timestep {args.give_up_at}")
        return 1
    print(f"baseline: mean {statistics.mean(finished):.0f}, best {min(finished)}")
    for text, scores in zip(args.variants, results[1:], strict=True):
        pairs = [(a, b) for a, b in zip(base, scores, strict=True) if a and b]
        if not pairs:
            print(f"no seed finished for both, failed {scores.count(None)}: {text}")
            continue
        diffs = [b - a for a, b in pairs]
        error = statistics.stdev(diffs) / len(diffs) ** 0.5 if len(diffs) > 1 else 0.0
        better = sum(d < 0 for d in diffs)
        mean, best = statistics.mean(b for _, b in pairs), min(b for _, b in pairs)
        print(
            f"{statistics.mean(diffs):+6.0f} (std err {error:3.0f}), better in {better} of {len(diffs)}, "
            f"mean {mean:.0f}, best {best}, failed {scores.count(None)}: {text}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
