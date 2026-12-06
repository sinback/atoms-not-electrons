"""Where do the lanes pickers' timesteps go? Read a solution file and classify every timestep.

    PYTHONPATH=src python3 -m fleet.analysis.lanes.measure [SOLUTION]

This assumes the lanes layout: robots 0-3 are the pickers, one per lane, and robot 4 is the
refill runner. For each picker, from its first pick onwards, every timestep is one of:
pick, fulfill, a move along the lane, a move between the lane's two rows, a move anywhere
else (the corridors), or idle. "Backtracking" is how much farther a picker travelled along
its lane during an order than the distance between the farthest cells it reached.
(Until 2026-12-01 this left out the cell the order's first move started from, which
overstated backtracking by exactly one move per order; docs/analysis/02 found it.)

This reads only the solution file, so it measures what the referee would replay, not what
the solver believes it did. It also prints the follow and head-on swap counts from
`fleet.analysis.passes`, which work for any solver.
"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict

from fleet.analysis.passes import passes
from fleet.lanes import LANES, SHELF_X
from warehouse import load_worklist

KINDS = ("pick", "fulfill", "lane, along", "  of which backtracking", "lane, row switch", "corridor", "idle")


def measure(
    solution_path: str, worklist_path: str = "worklists/BIG_ORDER.txt"
) -> tuple[int, dict[int, Counter]]:
    """Returns (score, {picker: timesteps by kind, plus "orders"})."""
    wl = load_worklist(worklist_path)
    lane_rows = {y for lane in LANES for y in lane}
    acts: dict[int, dict[int, tuple[str, int, int]]] = defaultdict(dict)
    end = 0
    with open(solution_path, encoding="utf-8") as f:
        for line in f:
            t, r, kind, x, y = line.split()
            acts[int(r)][int(t)] = (kind, int(x), int(y))
            end = max(end, int(t) + 1)
    per_picker: dict[int, Counter] = {}
    for r in range(len(LANES)):
        totals: Counter = Counter()
        pos = tuple(wl.robots[r].position)
        first_pick = min(t for t, a in acts[r].items() if a[0] == "pick")
        order: Counter = Counter()
        reached: list[int] = []
        for t in range(end):
            a = acts[r].get(t)
            if a is None:
                order["idle"] += t >= first_pick
            elif a[0] == "move":
                new = (a[1], a[2])
                if t >= first_pick:
                    in_lane = all(c[0] in SHELF_X and c[1] in lane_rows for c in (pos, new))
                    if in_lane and new[1] == pos[1]:
                        order["lane, along"] += 1
                        if not reached:
                            reached.append(pos[0])  # where the order's first move along the lane started
                        reached.append(new[0])
                    else:
                        order["lane, row switch" if in_lane else "corridor"] += 1
                pos = new
            elif t >= first_pick:
                order[a[0]] += 1
            if a and a[0] == "fulfill":
                if reached:
                    order["  of which backtracking"] += order["lane, along"] - (max(reached) - min(reached))
                totals.update(order)
                totals["orders"] += 1
                order, reached = Counter(), []
        per_picker[r] = totals
    return end, per_picker


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    score, per_picker = measure(args[0] if args else "solutions/fleet_lanes.txt")
    everyone: Counter = Counter()
    for totals in per_picker.values():
        everyone.update(totals)
    columns = [*per_picker.values(), everyone]
    print(f"score {score}; orders per picker {[c['orders'] for c in per_picker.values()]}")
    follows, swaps = passes(args[0] if args else "solutions/fleet_lanes.txt")
    print(f"robots following into a cell just left: {follows}; head-on swaps (a validator gap): {swaps}")
    print(
        f"{'timesteps per order':28}"
        + "".join(f"{'lane ' + str(r + 1):>9}" for r in per_picker)
        + f"{'all':>9}"
    )
    for kind in KINDS:
        print(f"{kind:28}" + "".join(f"{c[kind] / c['orders']:9.1f}" for c in columns))
    whole = [k for k in KINDS if not k.startswith(" ")]
    print(f"{'total':28}" + "".join(f"{sum(c[k] for k in whole) / c['orders']:9.1f}" for c in columns))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
