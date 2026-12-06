"""Which pallets do the pickers wait for, and go back for?

    PYTHONPATH=src python3 -m fleet.analysis.lanes.waiting [--compare SOLUTION] [--tuning JSON]

Use it when `fleet.analysis.lanes.measure` shows idle time or backtracking and the question is which pallets
cause it: the answer says which SKUs to place, stock or refill differently. It is written for
the lanes solver (robots 0-3 are its pickers), but the blame rules below apply to any solver
that logs the stops it skips and why. It was first written for sinback/atoms-not-electrons#31.

Runs the solver with its skip log on (`Solver.logs.skips`), which records every stop a picker
skips: the timestep, the robot, the pallet and why (its pallet was empty, away being refilled,
or the picker couldn't book its way to the standing cell). Then it replays the solution file
for robots 0-3, the pickers, and blames each idle timestep and each backtracking move on the
stop that robot most recently skipped and had not picked yet.

- Idle and backtracking are counted exactly as `fleet.analysis.lanes.measure` counts them, and the script
  checks that its totals equal `measure`'s.
- "Most recently skipped": a picker that can't pick re-tries every few timesteps and skips all
  its blocked stops each time, so several stops share the latest skip time. Of those, the blame
  goes to the one the robot picked first afterwards, i.e. the one whose wait actually ended.
- A stop is outstanding until the robot's next pick from that pallet's slot.
- Two kinds of event have no outstanding skipped stop, and are blamed differently:
  - A retrace move (walking forward again over cells already reached) comes after the robot
    picked the pallet it went back for. It takes the blame of the order's latest backward move.
  - An idle timestep with no skipped stop outstanding is a wait the robot planned into its route
    (`Chain.walk` waits where needed when a cell on the way, or the standing cell, is booked).
    It is blamed on the pallet the robot picks next, with the reason "planned wait".

With --compare, the script checks that the logged run wrote exactly the bytes of SOLUTION
(e.g. the file `python3 -m fleet` wrote), i.e. that logging changed nothing.
"""

from __future__ import annotations

import argparse
import bisect
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from fleet.analysis.lanes.measure import measure
from fleet.lanes import LANES, ROW_Y, SHELF_X, Solver, Tuning
from warehouse import load_worklist

WORKLIST = "worklists/BIG_ORDER.txt"
REASONS = ("empty", "away", "booked", "planned wait")
NOBODY = -1  # blame for a timestep with no outstanding skipped stop
HORIZON = 30  # timesteps after a "booked" skip in which to look for the robot holding the cell


def run(tuning: Tuning, out: Path) -> Solver:
    solver = Solver(load_worklist(WORKLIST), tuning)
    solver.logs.skips = []
    solver.solve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(solver.fleet.solution_text())
    return solver


def where(solver: Solver, pallet: int) -> tuple[int, str, int]:
    """(SKU, row, column) of a pallet's slot. Row is the shelf row 0-4, or the wall it stands at."""
    x, y = solver.layout.slot[pallet]
    row = str(ROW_Y.index(y)) if x in SHELF_X else ("wall L" if x < SHELF_X[0] else "wall R")
    return solver.layout.sku[pallet], row, x


def replay(path: Path, robots: range) -> tuple[int, dict]:
    """Per picker, the timesteps measure() counts as idle and the moves it counts as backtracking.

    Follows `fleet.analysis.lanes.measure.measure` step by step. Backtracking there is, per order, the moves
    along the lane minus the spread of the cells reached; here each along-move that doesn't
    widen the order's reached range is one of those, labelled by kind:
    - "first": the order's first along-move. measure() starts the range at that move's
      destination rather than the cell the robot came from, so this move always counts.
    - "backward": a move away from the end where the order is fulfilled.
    - "retrace": a move towards that end, over cells already reached.
    Each is (timestep, kind, the timestep of the order's latest backward move before it or None).
    """
    wl = load_worklist(WORKLIST)
    lane_rows = {y for lane in LANES for y in lane}
    acts: dict[int, dict[int, tuple[str, int, int]]] = defaultdict(dict)
    end = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            t, r, kind, x, y = line.split()
            acts[int(r)][int(t)] = (kind, int(x), int(y))
            end = max(end, int(t) + 1)
    out = {}
    for r in robots:
        pos = tuple(wl.robots[r].position)
        first_pick = min(t for t, a in acts[r].items() if a[0] == "pick")
        idle: list[int] = []  # counted
        tail: list[int] = []  # idle after the robot's last fulfill: measure() doesn't count these
        back: list[tuple[int, str, int | None]] = []
        order_idle: list[int] = []
        order_along: list[tuple[int, int, int]] = []  # (t, from x, to x)
        picks: dict[tuple[int, int], list[int]] = defaultdict(list)
        for t in range(end):
            a = acts[r].get(t)
            if a is None:
                if t >= first_pick:
                    order_idle.append(t)
            elif a[0] == "move":
                new = (a[1], a[2])
                if t >= first_pick:
                    in_lane = all(c[0] in SHELF_X and c[1] in lane_rows for c in (pos, new))
                    if in_lane and new[1] == pos[1]:
                        order_along.append((t, pos[0], new[0]))
                pos = new
            elif a[0] == "pick":
                picks[(a[1], a[2])].append(t)
            if a and a[0] == "fulfill":
                idle += order_idle
                if order_along:
                    heading = -1 if pos[0] < 30 else 1  # towards the corridor it fulfilled in
                    lo = hi = order_along[0][2]
                    back.append((order_along[0][0], "first", None))
                    last_backward = None
                    for tt, x0, x1 in order_along[1:]:
                        if (x1 - x0) != heading:
                            last_backward = tt
                        if x1 < lo or x1 > hi:
                            lo, hi = min(lo, x1), max(hi, x1)
                        elif (x1 - x0) == heading:
                            back.append((tt, "retrace", last_backward))
                        else:
                            back.append((tt, "backward", None))
                order_idle, order_along = [], []
        tail = order_idle
        out[r] = {"idle": idle, "tail": tail, "back": back, "picks": picks}
    return end, out


def blame(solver: Solver, robot: int, events: list[int], picks: dict) -> list[tuple[int, str]]:
    """For each timestep in `events`, the (pallet, reason) of the skipped stop it is waiting on.

    (NOBODY, "none") if no skipped stop is outstanding.
    """
    by_time: dict[int, list[tuple[int, str, float]]] = defaultdict(list)
    for t, r, pallet, reason in solver.logs.skips or ():
        if r != robot:
            continue
        times = picks.get(solver.layout.slot[pallet], [])
        i = bisect.bisect_left(times, t)
        resolved = times[i] if i < len(times) else float("inf")
        by_time[t].append((pallet, reason, resolved))
    skip_times = sorted(by_time)
    found = []
    for t in events:
        i = bisect.bisect_right(skip_times, t) - 1
        culprit = (NOBODY, "none")
        while i >= 0:
            open_ = [s for s in by_time[skip_times[i]] if s[2] > t]
            if open_:
                pallet, reason, _ = min(open_, key=lambda s: s[2])
                culprit = (pallet, reason)
                break
            i -= 1
        found.append(culprit)
    return found


def paths(path: Path) -> dict[int, tuple[list[int], list[tuple[int, int]]]]:
    """Every robot's moves: (timesteps, cells), with the start cell at timestep -1."""
    wl = load_worklist(WORKLIST)
    out = {r.id: ([-1], [tuple(r.position)]) for r in wl.robots}
    with open(path, encoding="utf-8") as f:
        for line in f:
            t, r, kind, x, y = line.split()
            if kind == "move":
                out[int(r)][0].append(int(t))
                out[int(r)][1].append((int(x), int(y)))
    return out


def visits(track: tuple[list[int], list[tuple[int, int]]], cell: tuple[int, int], t0: int, t1: int) -> bool:
    """Whether a robot stands on `cell` at any timestep in [t0, t1)."""
    times, cells = track
    i = bisect.bisect_right(times, t0) - 1  # where it stands at t0
    j = bisect.bisect_left(times, t1)
    return cell in cells[i:j]


def next_pick(solver: Solver, picks: dict, t: int) -> int:
    """The pallet the robot picks next after timestep t, or NOBODY."""
    at = {cell: pallet for pallet, cell in solver.layout.slot.items()}
    soonest = min(
        (
            (times[i], cell)
            for cell, times in picks.items()
            if (i := bisect.bisect_right(times, t)) < len(times)
        ),
        default=None,
    )
    return NOBODY if soonest is None else at[soonest[1]]


def table(title: str, counts: Counter, total: int, solver: Solver, n: int = 10) -> None:
    """The n pallets with the largest counts. Rank is the SKU's place by demand over the whole run."""
    print(f"\n{title} (total {total})")
    demand = solver.wl.total_demand
    rank = {sku: k for k, sku in enumerate(sorted(demand, key=lambda s: -demand[s]), 1)}
    print(f"{'pallet':>7} {'SKU':>4} {'rank':>5} {'row':>7} {'col':>4} {'count':>6} {'share':>7} {'cum.':>7}")
    cum = 0
    for pallet, c in [pc for pc in counts.most_common() if pc[0] != NOBODY][:n]:
        cum += c
        sku, row, x = where(solver, pallet)
        print(f"{pallet:7} {sku:4} {rank[sku]:5} {row:>7} {x:4} {c:6} {c / total:7.1%} {cum / total:7.1%}")
    if counts[NOBODY]:
        print(f"{'none':>7} {'':>4} {'':>5} {'':>7} {'':>4} {counts[NOBODY]:6} {counts[NOBODY] / total:7.1%}")


def concentration(label: str, counts: Counter, total: int, unit: str = "pallets") -> None:
    named = [c for p, c in counts.most_common() if p != NOBODY]
    cum, marks = 0, {}
    for k, c in enumerate(named, 1):
        cum += c
        for frac in (0.5, 0.8):
            if frac not in marks and cum >= frac * total:
                marks[frac] = k
    top = {k: sum(named[:k]) / total for k in (5, 10, 20)}
    print(
        f"{label}: {len(named)} {unit} involved; top 5/10/20 hold "
        f"{top[5]:.1%} / {top[10]:.1%} / {top[20]:.1%}; "
        f"50% needs {marks.get(0.5, '-')} {unit}, 80% needs {marks.get(0.8, '-')}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.lanes.waiting", description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=Path("solutions/waiting-analysis.txt"))
    parser.add_argument(
        "--compare", type=Path, help="a solution file the logged run must equal byte for byte"
    )
    parser.add_argument("--tuning", default="{}", help="JSON overrides for lanes.Tuning")
    args = parser.parse_args(argv)

    solver = run(Tuning(**json.loads(args.tuning)), args.out)
    print(f"score {solver.score()}; {len(solver.logs.skips)} skip events logged; solution -> {args.out}")
    if args.compare:
        same = args.compare.read_bytes() == args.out.read_bytes()
        print(f"identical to {args.compare}: {same}")
        if not same:
            return 1

    pickers = range(len(LANES))
    end, replayed = replay(args.out, pickers)
    score, per_picker = measure(str(args.out))
    orders = sum(c["orders"] for c in per_picker.values())
    want_idle = sum(c["idle"] for c in per_picker.values())
    want_back = sum(c["  of which backtracking"] for c in per_picker.values())
    idle_t = sum(len(v["idle"]) for v in replayed.values())
    back_n = sum(len(v["back"]) for v in replayed.values())
    tail_n = sum(len(v["tail"]) for v in replayed.values())
    print(
        f"\nlanes.measure: {orders} orders by robots 0-3; idle {want_idle} ({want_idle / orders:.2f}/order)"
    )
    print(f"               backtracking {want_back} ({want_back / orders:.2f}/order)")
    match = (idle_t, back_n) == (want_idle, want_back)
    print(f"this replay:   idle {idle_t}, backtracking {back_n}; match: {match}")
    print(f"               not counted by measure: {tail_n} idle timesteps after a picker's last fulfill")
    if (idle_t, back_n) != (want_idle, want_back) or score != end:
        return 1

    idle_by: Counter = Counter()
    back_by: Counter = Counter()
    idle_reason: Counter = Counter()
    back_reason: Counter = Counter()
    back_kind: Counter = Counter()
    real_back_kind: Counter = Counter()
    tenths = [Counter() for _ in range(10)]
    for r in pickers:
        v = replayed[r]
        for t, culprit in zip(v["idle"], blame(solver, r, v["idle"], v["picks"]), strict=True):
            pallet, reason = culprit
            if pallet == NOBODY:
                pallet = next_pick(solver, v["picks"], t)
                reason = "planned wait" if pallet != NOBODY else "none"
            idle_by[pallet] += 1
            idle_reason[reason] += 1
            tenths[t * 10 // end]["idle"] += 1
        # A retrace can undo a backward move that widened the range, so measure() didn't count it.
        moves = sorted({t for t, _, _ in v["back"]} | {u for _, _, u in v["back"] if u is not None})
        culprits = dict(zip(moves, blame(solver, r, moves, v["picks"]), strict=True))
        for t, kind, undoes in v["back"]:
            pallet, reason = culprits[undoes if undoes is not None else t]
            back_kind[kind] += 1
            tenths[t * 10 // end][kind] += 1
            if kind == "first":
                continue
            real_back_kind[kind, "blamed" if pallet != NOBODY else "unblamed"] += 1
            back_by[pallet] += 1
            back_reason[reason] += 1
    real_back = back_n - back_kind["first"]

    print(f"\nbacktracking by kind: {dict(back_kind)}")
    print(f"  backward and retrace moves, with and without a skipped stop to blame: {dict(real_back_kind)}")

    table("pallets blamed for the most idle timesteps", idle_by, idle_t, solver)
    table("pallets blamed for the most backtracking moves (backward + retrace)", back_by, real_back, solver)

    print("\nconcentration ('none' excluded from the counts but not from the totals)")
    concentration("idle", idle_by, idle_t)
    concentration("backtracking", back_by, real_back)
    sku_idle: Counter = Counter()
    sku_back: Counter = Counter()
    for counts, into in ((idle_by, sku_idle), (back_by, sku_back)):
        for pallet, c in counts.items():
            into[NOBODY if pallet == NOBODY else solver.layout.sku[pallet]] += c
    concentration("idle, by SKU", sku_idle, idle_t, "SKUs")
    concentration("backtracking, by SKU", sku_back, real_back, "SKUs")

    log = [e for e in solver.logs.skips if e[1] in pickers]
    events = Counter(reason for *_, reason in log)
    # (robot, pallet, picked at) -> (first skipped at, first reason)
    episodes: dict[tuple[int, int, float], tuple[int, str]] = {}
    for t, r, pallet, reason in log:
        times = replayed[r]["picks"].get(solver.layout.slot[pallet], [])
        i = bisect.bisect_left(times, t)
        episodes.setdefault((r, pallet, times[i] if i < len(times) else float("inf")), (t, reason))
    by_episode = Counter(reason for _, reason in episodes.values())
    wall = sum(1 for _, p, _ in episodes if solver.layout.slot[p][0] not in SHELF_X)
    print("\nskipped stops by reason (robots 0-3)")
    print(f"{'reason':12} {'events':>8} {'episodes':>9} {'idle blamed':>12} {'backtracking blamed':>20}")
    for reason in (*REASONS, "none"):
        print(
            f"{reason:12} {events[reason]:8} {by_episode[reason]:9} "
            f"{idle_reason[reason]:12} {back_reason[reason]:20}"
        )
    print(
        f"{'all':12} {len(log):8} {len(episodes):9} {idle_t:12} {real_back:20}"
        f"   ({wall} episodes at wall pallets)"
    )

    tracks = paths(args.out)
    holders: Counter = Counter()
    for (r, pallet, _), (t, reason) in episodes.items():
        if reason == "booked":
            stand = solver._stand(pallet, r)
            holders[tuple(o for o in tracks if o != r and visits(tracks[o], stand, t, t + HORIZON))] += 1
    print(f"\n'booked' episodes, by the other robots on the standing cell within {HORIZON} timesteps")
    for who, n in holders.most_common():
        print(f"  {'robot ' + ', '.join(map(str, who)) if who else 'nobody':12} {n}")

    print(f"\nover the run, in tenths of {end} timesteps")
    print(f"{'tenth':>5} {'idle':>6} {'backward':>9} {'retrace':>8} {'first':>6}")
    for k, c in enumerate(tenths):
        print(f"{k + 1:5} {c['idle']:6} {c['backward']:9} {c['retrace']:8} {c['first']:6}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
