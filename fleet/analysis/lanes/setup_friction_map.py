"""Where loaded robots take detours during the lanes solver's setup.

    PYTHONPATH=src python3 -m fleet.analysis.lanes.setup_friction_map [--tuning JSON] [--worst N]

Use it when setup takes longer than the distances say it should, to find out where the extra
moves go. A "leg" is a robot's walk between two dockings or undockings, and its detour is the
number of moves beyond the straight-line (Manhattan) distance between its ends. It prints the
detours by kind of leg, a map of where the costly legs start, and the worst N legs, which is
usually enough to point at the congestion or ordering rule responsible.

It runs `fleet.lanes.Solver` and reads its shelf slots, so it measures the lanes layout only.
The leg-and-detour idea needs nothing but a solution's dock, undock and move lines, so a
setup for another layout can be measured the same way by pointing the leg-splitting at that
solver's output. What it found for the lanes is in STORYTELLING, "A map of the friction".
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, replace

from fleet import bookings
from fleet.lanes import ROW_Y, Solver, Tuning
from warehouse import load_worklist

Cell = tuple[int, int]


@dataclass
class Leg:
    robot: int
    start: int  # timestep
    a: Cell
    b: Cell
    moves: int
    waits: int
    sides: tuple[Cell, ...]  # offsets of the pallets carried
    kind: str

    @property
    def detour(self) -> int:
        return self.moves - abs(self.a[0] - self.b[0]) - abs(self.a[1] - self.b[1])


def legs_of_setup(tuning: Tuning) -> tuple[list[Leg], Solver, int]:
    wl = load_worklist("worklists/BIG_ORDER.txt")
    solver = Solver(wl, tuning)
    slots = set(solver.layout.slot.values())
    shelf_bottom = ROW_Y[-1] + 2
    legs: list[Leg] = []
    commit = bookings.Chain.commit

    def record(chain: bookings.Chain) -> None:
        fleet = chain.fleet
        where = {state: pos for state, pos, _ in chain.states}
        where[chain.start] = fleet.robot_cell[chain.robot]
        carried = [offset for _, offset in fleet.carrying.get(chain.robot, ())]
        acts = {t: (kind, cell) for t, kind, cell in chain.acts}
        a, began, moves, waits, delivered = where[chain.start], chain.start, 0, 0, False

        def close(t: int) -> None:
            if not carried:
                kind = "empty"
            elif delivered:
                kind = "between slots (delivering)"
            elif a[1] > shelf_bottom and where[t][1] > shelf_bottom:
                kind = "inside the racks (gathering)"
            else:
                kind = "racks to the shelf"
            legs.append(Leg(chain.robot, began, a, where[t], moves, waits, tuple(carried), kind))

        for t in range(chain.start, chain.t):
            act = acts.get(t)
            if act is None:
                waits += 1
            elif act[0] == "move":
                moves += 1
            else:
                close(t)
                kind, cell = act
                offset = (cell[0] - where[t][0], cell[1] - where[t][1])
                if kind == "dock":
                    carried.append(offset)
                else:
                    carried.remove(offset)
                    delivered = delivered or cell in slots
                a, began, moves, waits = where[t], t, 0, 0
        close(chain.t)
        commit(chain)

    bookings.Chain.commit = record
    try:
        solver.solve(setup_only=True)
    finally:
        bookings.Chain.commit = commit
    return legs, solver, max(solver.fleet.free_at)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fleet.analysis.lanes.setup_friction_map", description=__doc__.splitlines()[0]
    )
    parser.add_argument("--tuning", default='{"haul_match": 1.0}', help="JSON of Tuning fields to change")
    parser.add_argument("--worst", type=int, default=12)
    args = parser.parse_args(argv)
    changes = json.loads(args.tuning)
    if "haul_keys" in changes:
        changes["haul_keys"] = tuple(changes["haul_keys"])
    legs, solver, end = legs_of_setup(replace(Tuning(), **changes))
    total = 5 * end
    print(f"setup ends at {end}; {total} robot-timesteps; {len(legs)} legs\n")

    print("detour moves by kind of leg and number of pallets carried:")
    table: Counter[tuple[str, int]] = Counter()
    count: Counter[tuple[str, int]] = Counter()
    straight: Counter[tuple[str, int]] = Counter()
    for leg in legs:
        key = (leg.kind, len(leg.sides))
        table[key] += leg.detour
        count[key] += 1
        straight[key] += leg.moves - leg.detour
    for key in sorted(table, key=lambda k: -table[k]):
        print(
            f"  {table[key]:5d} detour ({100 * table[key] / total:4.1f}% of setup) over {count[key]:3d} legs,"
            f" {straight[key]:5d} straight moves   {key[0]}, carrying {key[1]}"
        )

    print("\ndetour by which sides are loaded (N = pallet north of the robot, and so on):")
    name = {(0, -1): "N", (0, 1): "S", (-1, 0): "W", (1, 0): "E"}
    by_shape: Counter[str] = Counter()
    for leg in legs:
        if leg.sides:
            by_shape["".join(sorted(name[o] for o in leg.sides))] += leg.detour
    for shape, moves in by_shape.most_common():
        print(f"  {moves:5d}  {shape}")

    print("\nmap: detour moves of loaded legs, by the cell the leg starts from (each mark covers 2x2 cells)")
    print("     . 0   1-9: that many tens of moves, rounded up   # a pallet's rack or slot, no detour")
    heat: Counter[Cell] = Counter()
    for leg in legs:
        if leg.sides:
            heat[leg.a[0] // 2, leg.a[1] // 2] += leg.detour
    marked = {(x // 2, y // 2) for x, y in solver.layout.slot.values()}
    marked |= {(p.position.x // 2, p.position.y // 2) for p in solver.wl.pallets}
    for y in range(20):
        row = ""
        for x in range(30):
            moves = heat[x, y]
            row += str(min(9, -(-moves // 10))) if moves > 0 else ("#" if (x, y) in marked else ".")
        print(f"  y={2 * y:2d} {row}")

    print(f"\nthe {args.worst} worst loaded legs:")
    for leg in sorted((leg for leg in legs if leg.sides), key=lambda leg: -leg.detour)[: args.worst]:
        shape = "".join(sorted(name[o] for o in leg.sides))
        print(
            f"  t={leg.start:4d} robot {leg.robot} {leg.a}->{leg.b} carrying {shape}: {leg.moves} moves, "
            f"{leg.detour} detour, {leg.waits} waits  [{leg.kind}]"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
