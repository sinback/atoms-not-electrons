"""How full is each pallet when the lanes runner takes it to be refilled, and how many timesteps away is it?

    PYTHONPATH=src python3 -m fleet.analysis.lanes.refill_audit [--solution PATH]
    PYTHONPATH=src python3 -m fleet.analysis.lanes.refill_audit --sweep [--workers W]

Use it when deciding when a pallet should be refilled. Taken too early, a trip carries
capacity back that was never used; too late, pickers wait while it is away. The first form
runs the solver with its default tuning, reads `Solver.logs.refills` (logging only: the
solution file is byte-for-byte what `python3 -m fleet` writes), and prints how full each
pallet was when taken and how long it was gone. With --solution it also writes that file and
cross-checks every logged stock against the file's pick lines, so the log can be trusted.

--sweep reruns the whole solver with `Tuning.companion_below` and `Tuning.urgent` changed
one at a time, over several seeds, and prints score, trips, refills and picker idle time:
the two thresholds that decide when a pallet goes.

It needs a solver that logs its refills as `fleet.lanes.Solver` does. The questions carry
over to any design that refills on a threshold. A past result is in
docs/analysis/03-refill-audit.md.
"""

from __future__ import annotations

import argparse
import math
import statistics
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

from fleet.analysis.lanes.measure import measure
from fleet.lanes import DEFAULT, ROW_Y, Refill, Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"
BANDS = ((0.0, 0.05, "under 5%"), (0.05, 0.20, "5-20%"), (0.20, 0.40, "20-40%"), (0.40, 1.01, "40% or more"))
SEEDS = (471, 1, 2, 3, 4)
COMPANION_BELOW = (0.0, 0.15, 0.2975, 0.45, 0.6)
URGENT = (0.0108, 0.0216, 0.0432)


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "-"


def quantile(values: list[int], q: float) -> int:
    """The smallest value with at least a fraction q of the values at or below it."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * q) - 1)]


def cross_check(log: list[Refill], solution: Path) -> int:
    """Count the pick lines at each pallet's slot between refills; return how many records disagree.

    A pallet starts full when it reaches its slot during setup and again after every refill,
    and nothing else stands in its slot, so capacity minus the picks at that cell since it
    last came back must equal the stock logged when it was docked.
    """
    picks: dict[tuple[int, int], list[int]] = defaultdict(list)
    for line in solution.read_text().splitlines():
        t, _robot, kind, x, y = line.split()
        if kind == "pick":
            picks[int(x), int(y)].append(int(t))
    back_since: dict[int, int] = {}
    wrong = 0
    for r in sorted(log, key=lambda r: r.docked_at):
        since = back_since.get(r.pallet, 0)
        taken = sum(since <= t < r.docked_at for t in picks[r.slot])
        wrong += r.capacity - taken != r.stock
        back_since[r.pallet] = r.ready_at
    return wrong


def report(solver: Solver) -> None:
    log = solver.logs.refills
    trips: dict[int, list[Refill]] = defaultdict(list)
    for r in log:
        trips[r.trip].append(r)
    size = {t: len(rs) for t, rs in trips.items()}

    print(
        f"score {solver.score()}; refills {solver.stats.refills} in {solver.stats.trip_count} trips "
        "(solver's counters)"
    )
    print(f"refill log: {len(log)} refills in {len(trips)} trips")
    print("trips by number of pallets carried:", dict(sorted(Counter(size.values()).items())))
    print(f"trips started but abandoned before refilling anything: {solver.logs.trips_started - len(trips)}")
    where = {
        t: "wall" if rs[0].pallet in solver.layout.wall_side else f"row {ROW_Y.index(rs[0].slot[1])}"
        for t, rs in trips.items()
    }
    print(
        "trips by pallets carried, per row:",
        dict(sorted(Counter((where[t], n) for t, n in size.items()).items())),
    )
    dropped = sum(not any(r.main for r in rs) for rs in trips.values())
    print(f"trips whose main target was dropped (collect_tries), so only companions came back: {dropped}")

    print("\n## How full when taken (stock / capacity at docking)")
    print("| | " + " | ".join(b[2] for b in BANDS) + " | refills |")
    print("|---" * (len(BANDS) + 2) + "|")
    for label, group in (
        ("main target", [r for r in log if r.main]),
        ("companion", [r for r in log if not r.main]),
        ("all", log),
    ):
        counts = [sum(lo <= r.stock / r.capacity < hi for r in group) for lo, hi, _ in BANDS]
        cells = " | ".join(f"{n} ({pct(n, len(group))})" for n in counts)
        print(f"| {label} | {cells} | {len(group)} |")
    for label, group in (("main", [r for r in log if r.main]), ("companion", [r for r in log if not r.main])):
        fractions = [r.stock / r.capacity for r in group]
        print(
            f"{label}: median fill {statistics.median(fractions):.1%}, "
            f"mean {statistics.mean(fractions):.1%}, max {max(fractions):.1%}"
        )

    loads = sum(r.stock / r.capacity for r in log)
    print("\n## Stock thrown back")
    print(
        f"units on pallets when taken: {sum(r.stock for r in log)} of {sum(r.capacity for r in log)} "
        f"refilled capacity; as pallet-loads: {loads:.1f} "
        f"(main {sum(r.stock / r.capacity for r in log if r.main):.1f}, "
        f"companions {sum(r.stock / r.capacity for r in log if not r.main):.1f})"
    )

    floor = {
        sku: max(0, math.ceil(solver.wl.total_demand[sku] / solver.wl.sku_capacities[sku]) - n)
        for sku, n in Counter(solver.layout.sku).items()
    }
    print(
        f"fewest refills any solver could make (per SKU, ceil(demand / capacity) - pallets): "
        f"{sum(floor.values())}; this run made {len(log)}, {len(log) - sum(floor.values())} more"
    )
    # Per SKU, what was supplied either went to orders, came back on a refilled pallet, or is
    # still on the shelf at the end: (pallets + refills) * capacity = demand + thrown + left.
    # The floor leaves the least possible on the shelf, so the refills above it split exactly
    # into stock thrown back and stock left over beyond what the floor leaves.
    left = Counter()
    for p, st in enumerate(solver.pallets.stock):
        left[solver.layout.sku[p]] += st
    excess = 0.0
    for sku, n in Counter(solver.layout.sku).items():
        cap = solver.wl.sku_capacities[sku]
        excess += (left[sku] - ((n + floor[sku]) * cap - solver.wl.total_demand[sku])) / cap
    print(
        f"stock still on the pallets when the run ends: {sum(solver.pallets.stock)} units, "
        f"{sum(st / c for st, c in zip(solver.pallets.stock, solver.layout.cap, strict=True)):.1f} "
        "pallet-loads, "
        f"of which {excess:.1f} more than the fewest refills would leave"
    )
    above = len(log) - sum(floor.values())
    print(f"so the {above} refills above the floor = {loads:.1f} thrown back + {excess:.1f} left over")
    last = {r.pallet: r for r in sorted(log, key=lambda r: r.ready_at)}
    used = sorted((1 - solver.pallets.stock[p] / r.capacity, r.ready_at) for p, r in last.items())
    print(
        f"a pallet's last refill: {len(used)} pallets; the share of that refill used by the end, "
        f"median {statistics.median(u for u, _ in used):.0%}; "
        f"under half used: {sum(u < 0.5 for u, _ in used)}, "
        f"of those back after timestep 30,000: {sum(u < 0.5 and t > 30_000 for u, t in used)}"
    )

    print("\n## Time away (ready_at - docked_at), by trip size")
    print("| pallets on the trip | pallets | median | 90th percentile | max | mean |")
    print("|---|---|---|---|---|---|")
    for n in [*sorted(set(size.values())), None]:
        group = [r.ready_at - r.docked_at for r in log if n is None or size[r.trip] == n]
        print(
            f"| {'all' if n is None else n} | {len(group)} | {statistics.median(group):g} | "
            f"{quantile(group, 0.9)} | {max(group)} | {statistics.mean(group):.0f} |"
        )
    print("by role, all trip sizes:")
    for label, main in (("main", True), ("companion", False)):
        group = [r.ready_at - r.docked_at for r in log if r.main is main]
        print(
            f"  {label}: median {statistics.median(group):g}, 90th {quantile(group, 0.9)}, max {max(group)}"
        )
    away = sum(r.ready_at - r.docked_at for r in log)
    print(f"pallet-timesteps away in all: {away} ({away / solver.score():.2f} pallets away on average)")

    print("\n## Found too low by a picker before it was back (Solver.pallets.starved)")
    for label, group in (
        ("main", [r for r in log if r.main]),
        ("companion", [r for r in log if not r.main]),
        ("all", log),
    ):
        n = sum(r.starved for r in group)
        print(f"  {label}: {n} of {len(group)} ({pct(n, len(group))})")

    print("\n## Refills per row")
    print("| row | y | refills | of which companions | pallets in row | refills per pallet |")
    print("|---|---|---|---|---|---|")
    in_row = Counter(y for p, (_x, y) in solver.layout.slot.items() if p not in solver.layout.wall_side)
    for i, y in enumerate(ROW_Y):
        group = [r for r in log if r.slot[1] == y and r.pallet not in solver.layout.wall_side]
        companions = sum(not r.main for r in group)
        print(f"| {i} | {y} | {len(group)} | {companions} | {in_row[y]} | {len(group) / in_row[y]:.2f} |")
    walls = [r for r in log if r.pallet in solver.layout.wall_side]
    print(
        f"| wall | - | {len(walls)} | {sum(not r.main for r in walls)} | {len(solver.layout.wall_side)} | - |"
    )

    print("\n## The ten most refilled SKUs")
    print(
        "| SKU | refills | fewest possible | pallets | capacity | total demand | rows "
        "| median fill when taken |"
    )
    print("|---|---|---|---|---|---|---|---|")
    per_sku = Counter(r.sku for r in log)
    pallets = Counter(solver.layout.sku)
    for sku, n in sorted(per_sku.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
        rows = sorted({ROW_Y.index(p[1]) for p in (r.slot for r in log if r.sku == sku) if p[1] in ROW_Y})
        cap = solver.wl.sku_capacities[sku]
        fill = statistics.median(r.stock / r.capacity for r in log if r.sku == sku)
        where = "wall" if any(r.pallet in solver.layout.wall_side for r in log if r.sku == sku) else rows
        print(
            f"| {sku} | {n} | {floor[sku]} | {pallets[sku]} | {cap} | {solver.wl.total_demand[sku]} "
            f"| {where} | {fill:.0%} |"
        )


def run(tuning: Tuning) -> tuple[Tuning, dict | None]:
    """One whole run for the sweep. Returns None in place of the results if the run got stuck."""
    solver = Solver(load_worklist(WORKLIST), tuning)
    try:
        solver.solve()
    except RuntimeError:
        return tuning, None
    log = solver.logs.refills
    return tuning, {
        "score": solver.score(),
        "trips": solver.stats.trip_count,
        "refills": solver.stats.refills,
        "loads": sum(r.stock / r.capacity for r in log),
        "starved": sum(r.starved for r in log),
        "away": sum(r.ready_at - r.docked_at for r in log),
        "solution": solver.fleet.solution_text(),
    }


def idle_per_order(solution_text: str, scratch: Path) -> float:
    scratch.write_text(solution_text)
    _, per_picker = measure(str(scratch), WORKLIST)
    return sum(c["idle"] for c in per_picker.values()) / sum(c["orders"] for c in per_picker.values())


def sweep(workers: int, scratch: Path) -> None:
    trials = [replace(DEFAULT, seed=s, companion_below=c) for c in COMPANION_BELOW for s in SEEDS]
    trials += [replace(DEFAULT, seed=s, urgent=u) for u in URGENT if u != DEFAULT.urgent for s in SEEDS]
    results: dict[tuple[str, float], list[dict]] = defaultdict(list)
    with ProcessPoolExecutor(workers) as pool:
        for tuning, result in pool.map(run, trials):
            key = (
                ("urgent", tuning.urgent)
                if tuning.urgent != DEFAULT.urgent
                else ("companion_below", tuning.companion_below)
            )
            if result is None:
                print(f"stuck: {key} seed {tuning.seed}", flush=True)
                continue
            result["idle"] = idle_per_order(result.pop("solution"), scratch)
            result["seed"] = tuning.seed
            results[key].append(result)
            print(f"{key} seed {tuning.seed}: {result}", flush=True)
    print(f"\nmeans over seeds {SEEDS} (the default tuning is companion_below 0.2975, urgent 0.0216)")
    print(
        "| change | runs | score | seed 471 | trips | refills | pallet-loads thrown back "
        "| refills found too low | idle per order |"
    )
    print("|---|---|---|---|---|---|---|---|---|")
    for key in sorted(results, key=lambda k: (k[0] != "companion_below", k[1])):
        rs = results[key]
        at_471 = next((r["score"] for r in rs if r["seed"] == 471), "stuck")

        def mean(field: str, rs: list[dict] = rs) -> float:
            return statistics.mean(r[field] for r in rs)

        print(
            f"| {key[0]} = {key[1]:g} | {len(rs)} | {mean('score'):.0f} | {at_471} | {mean('trips'):.0f} "
            f"| {mean('refills'):.0f} | {mean('loads'):.1f} | {mean('starved'):.0f} | {mean('idle'):.1f} |"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fleet.analysis.lanes.refill_audit", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--solution", type=Path, help="also write the solution here and cross-check against it"
    )
    parser.add_argument("--sweep", action="store_true", help="rerun with other thresholds and seeds")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    if args.sweep:
        scratch = Path("solutions/refill_audit_sweep.txt")
        scratch.parent.mkdir(parents=True, exist_ok=True)
        sweep(args.workers, scratch)
        return 0
    solver = Solver(load_worklist(WORKLIST))
    solver.solve()
    report(solver)
    if args.solution:
        args.solution.parent.mkdir(parents=True, exist_ok=True)
        args.solution.write_text(solver.fleet.solution_text())
        wrong = cross_check(solver.logs.refills, args.solution)
        print(
            f"\ncross-check against {args.solution}: "
            f"{wrong} of {len(solver.logs.refills)} logged stocks disagree"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
