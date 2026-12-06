"""What makes a good seed different from an average one? Run the solver on many seeds and compare.

    PYTHONPATH=src python3 -m fleet.analysis.lanes.seeds run [--seeds 1-100] [--workers W] [--log PATH]
    PYTHONPATH=src python3 -m fleet.analysis.lanes.seeds report [--log PATH] [--also PATH]

Use it when the spread between seeds is large: the measurements that separate the best runs
from the rest show what to make the solver do on purpose, instead of hoping for a lucky
seed. `run` solves the Big Order once per seed with everything else at its defaults
(`replace(Tuning(), seed=k)`), and appends one JSON line of measurements per run to the log.
Seeds already in the log are skipped, so a long run can be stopped and resumed. `report`
reads the log and prints Markdown tables; `--also` shows another log beside them, to compare
a changed solver against the same measurements.

Every measurement comes from the lanes solver's own counters, its record of fulfilled orders
(`Solver.logs.fulfils`), or `fleet.analysis.lanes.measure` applied to the solution text it would write. A
past result is in docs/analysis/01-what-makes-a-good-seed.md.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

from fleet.analysis.lanes.measure import measure
from fleet.lanes import LANES, RUNNER, Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"
LOG = Path("solutions/analysis/seeds.jsonl")

# Per order of the four pickers, as `fleet.analysis.lanes.measure` classifies their timesteps.
PER_ORDER = {
    "idle": "idle",
    "backtracking": "  of which backtracking",
    "row switches": "lane, row switch",
    "corridor moves": "corridor",
    "moves along the lane": "lane, along",
}

# (key, description) in the order the issue lists them; the report ranks them.
LABELS = {
    "refills": "refills (`solver.stats.refills`)",
    "trips": "refill trips (`solver.stats.trip_count`)",
    "pallets per trip": "pallets per refill trip",
    "floated": "orders picked by the runner (`solver.stats.floated`)",
    **{f"{name} per order": f"{name} per picker order" for name in PER_ORDER},
    "picker timesteps per order": "all picker timesteps per order (pick + fulfill + moves + idle)",
    "busiest lane orders": "orders handled in the busiest lane (runner's included)",
    "quietest lane orders": "orders handled in the quietest lane",
    "lane spread": "busiest minus quietest lane, in orders",
    "setup done": "setup finished: the last robot's first pick",
    "setup mean": "mean first pick over the five robots",
    "end wait, total": "timesteps robots sat finished at the end, summed over five",
    "end wait, worst": "the longest any one robot sat finished at the end",
}


def run_one(seed: int) -> dict:
    """Solve with this seed and return its measurements."""
    solver = Solver(load_worklist(WORKLIST), replace(Tuning(), seed=seed))
    solver.solve()
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete_on_close=False) as f:
        f.write(solver.fleet.solution_text())
        f.close()
        score, per_picker = measure(f.name, WORKLIST)
    assert score == solver.score(), (score, solver.score())

    pickers: Counter = Counter()
    for totals in per_picker.values():
        pickers.update(totals)
    whole = ("pick", "fulfill", "lane, along", "lane, row switch", "corridor", "idle")

    lanes = Counter(lane for _, lane, _, _ in solver.logs.fulfils)
    lane_orders = [lanes[lane] for lane in range(len(LANES))]

    first_pick: dict[int, int] = {}
    last_fulfil: dict[int, int] = {}
    last_action: dict[int, int] = {}
    for t, r, kind, _, _ in solver.fleet.done_actions():
        last_action[r] = max(last_action.get(r, -1), t)
        if kind == "pick":
            first_pick[r] = min(first_pick.get(r, t), t)
        elif kind == "fulfill":
            last_fulfil[r] = max(last_fulfil.get(r, -1), t)
    # A picker's work ends with its last fulfill (it may walk out of its lane afterwards).
    # The runner's ends with its last action of any kind: it may end the run refilling.
    finished = {r: last_fulfil[r] for r in range(len(LANES))}
    finished[RUNNER] = last_action[RUNNER]
    end_wait = [solver.score() - 1 - t for t in finished.values()]

    return {
        "seed": seed,
        "score": solver.score(),
        "refills": solver.stats.refills,
        "trips": solver.stats.trip_count,
        "pallets per trip": solver.stats.refills / solver.stats.trip_count,
        "floated": solver.stats.floated,
        **{f"{name} per order": pickers[kind] / pickers["orders"] for name, kind in PER_ORDER.items()},
        "picker timesteps per order": sum(pickers[k] for k in whole) / pickers["orders"],
        "lane orders": lane_orders,
        "busiest lane orders": max(lane_orders),
        "quietest lane orders": min(lane_orders),
        "lane spread": max(lane_orders) - min(lane_orders),
        "first picks": [first_pick[r] for r in sorted(first_pick)],
        "setup done": max(first_pick.values()),
        "setup mean": statistics.fmean(first_pick.values()),
        "end waits": end_wait,
        "end wait, total": sum(end_wait),
        "end wait, worst": max(end_wait),
    }


def seeds(spec: str) -> list[int]:
    low, _, high = spec.partition("-")
    return list(range(int(low), int(high or low) + 1))


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def run(args: argparse.Namespace) -> int:
    done = {row["seed"] for row in load(args.log)} if args.log.exists() else set()
    todo = [s for s in seeds(args.seeds) if s not in done]
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(args.workers) as pool, args.log.open("a") as log:
        for row in pool.map(run_one, todo):
            log.write(json.dumps(row) + "\n")
            log.flush()
            print(f"seed {row['seed']:4}: {row['score']}", flush=True)
    return 0


def fmt(value: float) -> str:
    return f"{value:,.2f}" if abs(value) < 10 else f"{value:,.1f}"


def account(row: dict) -> dict[str, float]:
    """Split a run's score into where the four pickers' time went. The parts add up to the score.

    For each picker, score = its first pick + the timesteps from then to its last fulfill
    + the timesteps it sat finished after that. Averaging over the four pickers:
    """
    pickers = range(len(LANES))
    picker_orders = 1000 - row["floated"]
    parts = {
        "setup: mean first pick of the four pickers": statistics.fmean(
            row["first picks"][r] for r in pickers
        ),
        "orders: picker timesteps per order x picker orders / 4": row["picker timesteps per order"]
        * picker_orders
        / 4,
        "end: mean timesteps a picker sat finished": statistics.fmean(row["end waits"][r] for r in pickers),
    }
    assert abs(sum(parts.values()) - row["score"]) < 1e-6, (row["seed"], parts)
    return parts


def report(args: argparse.Namespace) -> int:
    rows = sorted(load(args.log), key=lambda row: (row["score"], row["seed"]))
    also = load(args.also) if args.also else []
    scores = [row["score"] for row in rows]
    n = len(rows)
    q1, q2, q3 = statistics.quantiles(scores, n=4, method="inclusive")
    print(f"{n} runs, seeds {min(r['seed'] for r in rows)}-{max(r['seed'] for r in rows)}\n")
    print("| min | 25% | median | 75% | max | mean | std. dev. |")
    print("|---|---|---|---|---|---|---|")
    print(
        f"| {scores[0]:,} | {q1:,.0f} | {q2:,.0f} | {q3:,.0f} | {scores[-1]:,} "
        f"| {statistics.fmean(scores):,.0f} | {statistics.stdev(scores):,.0f} |"
    )
    print(f"\nbest 10 seeds: {', '.join(str(r['seed']) for r in rows[:10])}")
    print(f"worst 10 seeds: {', '.join(str(r['seed']) for r in rows[-10:])}")
    for row in also:
        z = (row["score"] - statistics.fmean(scores)) / statistics.stdev(scores)
        print(f"seed {row['seed']} (from {args.also}): {row['score']:,}, {z:+.1f} std. dev. from the mean")
    print()

    best, worst = rows[:10], rows[-10:]
    extra = "".join(f" seed {row['seed']} |" for row in also)
    table = []
    for key, label in LABELS.items():
        values = [row[key] for row in rows]
        r = statistics.correlation(values, scores)
        rho = statistics.correlation(values, scores, method="ranked")
        b = statistics.fmean(row[key] for row in best)
        w = statistics.fmean(row[key] for row in worst)
        table.append((abs(r), label, r, rho, b, w, [row[key] for row in also]))
    table.sort(key=lambda entry: -entry[0])
    print(f"| measurement | Pearson r with score | Spearman rank r | best 10 mean | worst 10 mean |{extra}")
    print("|---|---|---|---|---|" + "---|" * len(also))
    for _, label, r, rho, b, w, more in table:
        cells = "".join(f" {fmt(v)} |" for v in more)
        print(f"| {label} | {r:+.2f} | {rho:+.2f} | {fmt(b)} | {fmt(w)} |{cells}")

    print("\nWhere the score goes (the three parts add up to the score in every run):\n")
    print(f"| part | Pearson r with score | best 10 mean | worst 10 mean | worst minus best |{extra}")
    print("|---|---|---|---|---|" + "---|" * len(also))
    parts = [account(row) for row in rows]
    for name in parts[0]:
        values = [part[name] for part in parts]
        b = statistics.fmean(values[:10])
        w = statistics.fmean(values[-10:])
        cells = "".join(f" {fmt(account(row)[name])} |" for row in also)
        r = statistics.correlation(values, scores)
        print(f"| {name} | {r:+.2f} | {fmt(b)} | {fmt(w)} | {w - b:+,.1f} |{cells}")
    b, w = statistics.fmean(scores[:10]), statistics.fmean(scores[-10:])
    cells = "".join(f" {row['score']:,} |" for row in also)
    print(f"| score | | {b:,.1f} | {w:,.1f} | {w - b:+,.1f} |{cells}")

    # The orders part is a product; split its best-to-worst gap into its two factors.
    per = [row["picker timesteps per order"] for row in rows]
    count = [(1000 - row["floated"]) / 4 for row in rows]
    per_b, per_w = statistics.fmean(per[:10]), statistics.fmean(per[-10:])
    cnt_b, cnt_w = statistics.fmean(count[:10]), statistics.fmean(count[-10:])
    print(
        f"\nOf the orders part's gap: slower orders {(per_w - per_b) * cnt_b:+,.1f}, "
        f"more orders left to the pickers {(cnt_w - cnt_b) * per_w:+,.1f} "
        f"(per order {fmt(per_b)} -> {fmt(per_w)}, orders per picker {fmt(cnt_b)} -> {fmt(cnt_w)})"
    )

    print("\nHow the strongest measurements move with each other (Pearson r over the runs):\n")
    keys = ["backtracking per order", "idle per order", "end wait, worst", "trips", "floated"]
    print("| |" + "".join(f" {k} |" for k in keys))
    print("|---|" + "---|" * len(keys))
    for a in keys:
        cells = "".join(
            f" {statistics.correlation([r[a] for r in rows], [r[b] for r in rows]):+.2f} |" for b in keys
        )
        print(f"| {a} |{cells}")
    net = [row["moves along the lane per order"] - row["backtracking per order"] for row in rows]
    print(
        f"\nMoves along the lane minus backtracking, per order: mean {statistics.fmean(net):.2f}, "
        f"std. dev. {statistics.stdev(net):.3f}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.lanes.seeds", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="solve once per seed and log the measurements")
    p_run.add_argument("--seeds", default="1-100", help="a range, e.g. 1-100")
    p_run.add_argument("--workers", type=int, default=4)
    p_report = sub.add_parser("report", help="print the tables from the log")
    for p in (p_run, p_report):
        p.add_argument("--log", type=Path, default=LOG)
    p_report.add_argument("--also", type=Path, help="a log of other runs to show beside the tables")
    args = parser.parse_args(argv)
    return run(args) if args.command == "run" else report(args)


if __name__ == "__main__":
    raise SystemExit(main())
