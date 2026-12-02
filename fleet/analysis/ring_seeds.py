"""Compare ring-solver settings on the same seeds, so that a difference comes with its spread.

    PYTHONPATH=src python3 -m fleet.analysis.ring_seeds --seeds 24 \\
        '{"rings": 2}' '{"rings": 2, "singles_at_gap": false}'

Each argument is a JSON object of `rings.Tuning` overrides. Every setting is run on the same
seeds (a seed shuffles the order the orders are offered in), from a staged start unless
`--real` is given. It prints each setting's mean and standard deviation, and for every
setting after the first, its difference from the first, paired by seed, with the standard
error of that difference. One run proves nothing: the seed alone moves a score by hundreds.
"""

from __future__ import annotations

import argparse
import json
import statistics
from concurrent.futures import ProcessPoolExecutor

from fleet import rings
from warehouse import load_worklist


def one(job: tuple[str, int, bool]) -> tuple[str, int, int | None]:
    setting, seed, real = job
    tuning = rings.Tuning(**{**json.loads(setting), "seed": seed})
    wl = load_worklist("worklists/BIG_ORDER.txt")
    # The layout is worked out from the real worklist (it depends on where the pallets start),
    # and a staged run has to be told it.
    solver = rings.Solver(wl if real else rings.staged(wl, tuning), tuning, rings.lay_out(wl, tuning))
    try:
        solver.solve()
    except RuntimeError:
        return setting, seed, None
    return setting, seed, solver.score()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("settings", nargs="+")
    ap.add_argument("--seeds", type=int, default=16)
    ap.add_argument("--real", action="store_true", help="include setup, from the real start")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--top", type=int, default=1, help="also list this many of the lowest scores")
    args = ap.parse_args()
    jobs = [(setting, seed, args.real) for seed in range(args.seeds) for setting in args.settings]
    scores: dict[str, dict[int, int | None]] = {setting: {} for setting in args.settings}
    with ProcessPoolExecutor(args.workers) as pool:
        for setting, seed, score in pool.map(one, jobs):
            scores[setting][seed] = score
    base = scores[args.settings[0]]
    for setting in args.settings:
        mine = scores[setting]
        done = [v for v in mine.values() if v is not None]
        line = f"{setting}: {len(done)} of {args.seeds} finished"
        if len(done) > 1:
            best = min((v, k) for k, v in mine.items() if v is not None)
            line += f", mean {statistics.mean(done):.0f}, sd {statistics.stdev(done):.0f}"
            line += f", best {best[0]} (seed {best[1]})"
            if args.top > 1:
                ranked = sorted((v, k) for k, v in mine.items() if v is not None)[: args.top]
                line += "; lowest: " + ", ".join(f"{v} (seed {k})" for v, k in ranked)
        if setting != args.settings[0]:
            pairs = [mine[k] - base[k] for k in mine if mine[k] is not None and base[k] is not None]
            if len(pairs) > 1:
                se = statistics.stdev(pairs) / len(pairs) ** 0.5
                diff = statistics.mean(pairs)
                line += f"; minus the first: {diff:+.0f} (standard error {se:.0f}, {len(pairs)} pairs)"
        print(line, flush=True)


if __name__ == "__main__":
    main()
