"""How much robot time goes on refilling, and how much of that is walking to the pallet?

    PYTHONPATH=src python3 -m fleet.analysis.refill_time solutions/SOLUTION_FILE

Use it to judge an idea for cheaper refills (a depot, a nearer robot, carrying more per trip)
before building it: it shows which part of a refill trip the idea would shorten. It reads
only the solution file and the worklist, so it works on any solver's output. For each robot,
from its first pick onwards (so setup is left out), every timestep goes into one of these:

- order work: picking, fulfilling, and the walking and waiting between those;
- to the pallet: with no pallet docked, walking to a pallet it has not just set down. This
  is the start of a refill trip, and the part a nearer robot could shorten;
- round a pallet: with no pallet docked, between undocking a pallet and docking that same
  pallet again from another side;
- carrying down: one or more pallets docked, until the robot first stands on the bottom row;
- carrying back: one or more pallets docked, from then until the last is back in its slot;
- docking: the dock and undock actions themselves;
- back to picking: from the last undock of a trip to the robot's next pick or fulfil.

A trip starts at each "to the pallet" walk. A robot holding picked items (its order
unfinished) during a trip is still counted as refilling, and reported separately.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict

from warehouse import load_worklist

KINDS = (
    "order work",
    "to the pallet",
    "round a pallet",
    "carrying down",
    "carrying back",
    "docking",
    "back to picking",
)
BOTTOM = 39


def refill_time(
    path: str, worklist: str = "worklists/BIG_ORDER.txt"
) -> tuple[int, dict[int, Counter], list[dict]]:
    wl = load_worklist(worklist)
    acts: dict[int, dict[int, tuple[str, int, int]]] = defaultdict(dict)
    end = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            t, r, kind, x, y = line.split()
            acts[int(r)][int(t)] = (kind, int(x), int(y))
            end = max(end, int(t) + 1)
    totals: dict[int, Counter] = {}
    trips: list[dict] = []
    for robot, mine in sorted(acts.items()):
        start = min(t for t, a in mine.items() if a[0] == "pick")
        count: Counter = Counter()
        pos = tuple(wl.robots[robot].position)
        carrying = holding = 0
        phase = "order work"  # what the walking and waiting since the last action counts as
        last_undock = None
        been_down = False
        trip: dict | None = None
        walked = 0  # timesteps since the last action that is not a move
        for t in range(end):
            act = mine.get(t)
            kind = act[0] if act else "wait"
            if kind == "move":
                pos = (act[1], act[2])
            if t < start:
                continue
            if kind in ("move", "wait"):
                walked += 1
                if carrying:
                    been_down = been_down or pos[1] == BOTTOM
                    count["carrying back" if been_down else "carrying down"] += 1
                    walked = 0
                continue
            # A real action. First settle what the walk before it was.
            cell = (act[1], act[2])
            if not carrying and walked:
                if kind == "dock":
                    here = "round a pallet" if cell == last_undock else "to the pallet"
                    if here == "to the pallet":
                        if trip is not None:
                            trips.append(trip)
                        trip = {"robot": robot, "to": walked, "holding": holding, "picks": 0, "pallets": 0}
                        trip["from"] = phase
                elif phase == "undock":
                    here = "back to picking"
                    if trip is not None:
                        trip["back"] = walked
                        trips.append(trip)
                        trip = None
                else:
                    here = "order work"
                count[here] += walked
            walked = 0
            if kind == "dock":
                if trip is None:  # docked from where it stood: a trip with no walk to it
                    trip = {
                        "robot": robot,
                        "to": 0,
                        "holding": holding,
                        "picks": 0,
                        "pallets": 0,
                        "from": phase,
                    }
                count["docking"] += 1
                carrying += 1
                trip["pallets"] = max(trip["pallets"], carrying)
            elif kind == "undock":
                count["docking"] += 1
                carrying -= 1
                last_undock = cell
                if not carrying:
                    been_down = False
            elif kind == "pick":
                count["carrying back" if been_down else "carrying down" if carrying else "order work"] += 1
                holding += 1
                if carrying and trip is not None:
                    trip["picks"] += 1
            elif kind == "fulfill":
                count["order work"] += 1
                holding = 0
            phase = kind
            if trip is not None and holding:
                count["on a trip while holding items"] += 1
        if trip is not None:
            trips.append(trip)
        totals[robot] = count
    return end, totals, trips


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.refill_time", description=__doc__.splitlines()[0])
    parser.add_argument("solution")
    args = parser.parse_args(argv)
    end, totals, trips = refill_time(args.solution)
    print(f"score {end}\n")
    head = "".join(f"{'robot ' + str(r):>10s}" for r in totals)
    print(f"{'robot-timesteps after setup':30s}{head}{'all':>10s}")
    for kind in KINDS:
        row = [totals[r][kind] for r in totals]
        print(f"{kind:30s}" + "".join(f"{v:10d}" for v in row) + f"{sum(row):10d}")
    refill = {r: sum(totals[r][k] for k in KINDS[1:]) for r in totals}
    whole = {r: sum(totals[r][k] for k in KINDS) for r in totals}
    shares = "".join(f"{100 * refill[r] / whole[r]:9.1f}%" for r in totals)
    overall = 100 * sum(refill.values()) / sum(whole.values())
    print(f"{'refilling, share of its time':30s}{shares}{overall:9.1f}%")
    n = len(trips)
    if n:
        to = sorted(trip["to"] for trip in trips)
        print(f"\n{n} refill trips")
        print(f"  walk to the first pallet: mean {sum(to) / n:.1f}, median {to[n // 2]}, longest {to[-1]}")
        after_trip = [trip["to"] for trip in trips if trip["from"] == "undock"]
        after_order = [trip["to"] for trip in trips if trip["from"] != "undock"]
        for label, walks in (("straight after another trip", after_trip), ("after picking", after_order)):
            if walks:
                print(f"    {label}: {len(walks)} trips, mean {sum(walks) / len(walks):.1f}")
        back = [trip["back"] for trip in trips if "back" in trip]
        print(f"  trips followed by picking: {len(back)}, mean walk back {sum(back) / max(1, len(back)):.1f}")
        print(f"  trips begun while holding items: {sum(1 for trip in trips if trip['holding'])}")
        print(f"  picks made while a pallet was docked: {sum(trip['picks'] for trip in trips)}")
        by = Counter(trip["pallets"] for trip in trips)
        print("  most pallets docked at once: " + ", ".join(f"{k}: {v} trips" for k, v in sorted(by.items())))
        held = sum(totals[r]["on a trip while holding items"] for r in totals)
        print(f"  actions taken on a trip while holding picked items: {held}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
