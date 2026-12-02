"""How a refill trip's carrying time splits between the open floor and the shelf.

    PYTHONPATH=src python3 -m fleet.analysis.refill_floor [--tuning '{"seed": 1}']

Runs the solver once and reads its `refill_log`. For each trip, from the first dock to the
last pallet back in its slot, robot 4's timesteps are split into "floor" (standing below the
shelf, y >= 13, where a robot may be any width) and "shelf" (in the lanes and corridors).
Trips are grouped by the row they served. Row 4 is reached from the floor, so its handling
counts as floor time.

Only the floor part can be saved by carrying more pallets per trip (a depot, a fourth pallet):
lane handling happens once per pallet whatever the trip size.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict

from fleet import lanes
from warehouse import load_worklist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.refill_floor", description=__doc__.splitlines()[0])
    parser.add_argument("--tuning", default="{}", help="JSON overrides for lanes.Tuning")
    parser.add_argument("--worklist", default="worklists/BIG_ORDER.txt")
    args = parser.parse_args(argv)

    wl = load_worklist(args.worklist)
    solver = lanes.solve(wl, lanes.Tuning(**json.loads(args.tuning)))
    pretend = lanes.pretend(solver.tuning)
    note = f"  [PRETEND WORLD, {pretend}: not a legal solution]" if pretend else ""
    print(f"score {solver.done_at}, {solver.refills} refills in {solver.trip_count} trips{note}")

    floor_y = lanes.ROW_Y[-1] + 1
    moves = {}
    for t, robot, kind, x, y in solver.fleet.done_actions():  # not solution_text: pretend runs work too
        if robot == lanes.RUNNER and kind == "move":
            moves[t] = (x, y)
    pos, cell = [], tuple(wl.robots[lanes.RUNNER].position)
    for t in range(solver.done_at + 1):
        cell = moves.get(t, cell)
        pos.append(cell)  # where the runner stands at the end of timestep t

    row_of = {y: i for i, y in enumerate(lanes.ROW_Y)}
    trips = defaultdict(list)
    for refill in solver.refill_log:
        trips[refill.trip].append(refill)
    print("pallets per trip:", dict(sorted(Counter(len(v) for v in trips.values()).items())))

    groups: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])  # trips, pallets, floor, shelf
    total = [0, 0, 0, 0]
    for refills in trips.values():
        start = min(r.docked_at for r in refills)
        end = max(r.ready_at for r in refills)
        floor = sum(1 for t in range(start, end) if pos[t][1] >= floor_y)
        rows = sorted(
            {"wall" if r.pallet in solver.wall_side else f"row {row_of[r.slot[1]]}" for r in refills}
        )
        for acc in (groups["+".join(rows)], total):
            acc[0] += 1
            acc[1] += len(refills)
            acc[2] += floor
            acc[3] += end - start - floor

    head = ("served", "trips", "pallets", "floor/trip", "shelf/trip", "floor total")
    print(f"{head[0]:10} {head[1]:>5} {head[2]:>7} {head[3]:>10} {head[4]:>10} {head[5]:>11}")
    for name, (n, pallets, floor, shelf) in sorted(groups.items(), key=lambda kv: -kv[1][0]):
        print(f"{name:10} {n:5} {pallets:7} {floor / n:10.1f} {shelf / n:10.1f} {floor:11}")
    n, pallets, floor, shelf = total
    print(f"{'all':10} {n:5} {pallets:7} {floor / n:10.1f} {shelf / n:10.1f} {floor:11}", end="")
    print(f"  (shelf total {shelf})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
