"""Rings: every robot walks the same loop, one lap per order.

    PYTHONPATH=src python3 -m fleet.rings [--rings 1|2] [--out DIR]

A ring is two one-cell corridors three cells apart: down the west one, across the bottom,
up the east one, and fulfill on row 0. Each corridor sees a column of 25 pallets on either
side, so one lap passes four columns: all 100 SKUs. Traffic is one-way, so nobody owns
anything and all five robots pick.

    x offset  -1 0 1 2 3 4          one ring: 100 pallets stand, 140 are spare
    row 0        f   f              f: dead-end cells to fulfill and rest in
    row 1      . . . . . .
    rows 2-26  O v i i ^ O          O: open floor behind it. i: enclosed, back to back
    row 27       . . . .

With two rings side by side the column between them is shared (it holds the single-pallet
SKUs and the 20 calmest others), and 175 pallets stand.

Where this is: setup is not built. `staged` returns the Big Order with every pallet already
in its slot or in the staging rows below the ring, and the solver starts from that. See
docs/analysis/04-comb-bound.md for how the layout was chosen, and `fleet/analysis/comb_toy.py`
for the toy the numbers there came from.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from fleet.core import Cell, Chain, Fleet, NoPlan
from warehouse import dump_worklist, load_worklist
from warehouse.model import Pallet, Position, Robot, Worklist

TOP = 2  # y of the first pallet in each column; rows above are free
ROWS = 25
BOTTOM = TOP + ROWS  # the row robots cross under the columns
STAGING_ROWS = (31, 34, 37)  # spare pallets wait here, each row reached from the two rows below it


@dataclass(frozen=True)
class Tuning:
    """Every number that was chosen rather than derived."""

    rings: int = 1
    x0: int | None = None  # x of the first ring's west corridor
    look: int = 4  # waiting orders a free robot chooses among
    endless: bool = False  # pallets never run out: for bounds only
    nap: int = 2  # timesteps a robot that couldn't plan waits before trying again


@dataclass
class Layout:
    """Which SKU stands in which cell, and where a robot stands to pick it."""

    slot_sku: dict[Cell, int] = field(default_factory=dict)
    # per ring: SKU -> (standing cell, pallet cell), and the ring's two corridors
    reach: list[dict[int, tuple[Cell, Cell]]] = field(default_factory=list)
    down: list[int] = field(default_factory=list)
    up: list[int] = field(default_factory=list)
    pockets: list[Cell] = field(default_factory=list)
    staging: list[Cell] = field(default_factory=list)
    open_side: dict[Cell, int] = field(default_factory=dict)  # outer slots: dx towards open floor


def lay_out(wl: Worklist, tuning: Tuning) -> Layout:
    """A first guess at placement: the SKUs that run out most stand where they are easiest
    to reach, in the outer columns and lowest, nearest the replenishment row."""
    n = wl.num_skus
    load = {s: wl.total_demand[s] / wl.sku_capacities[s] for s in range(n)}
    copies = {s: len(wl.pallets_by_sku[s]) for s in range(n)}
    out = Layout()
    if tuning.rings == 1:
        x0 = 50 if tuning.x0 is None else tuning.x0
        by_load = sorted(range(n), key=lambda s: -load[s])
        columns = {-1: by_load[0:50:2], 4: by_load[1:50:2], 1: by_load[50::2], 2: by_load[51::2]}
        corridors = [x0, x0 + 3]
        sees = {-1: [0], 1: [0], 2: [1], 4: [1]}
        rings = [(0, 1)]
        outer = {-1: -1, 4: 1}
    else:
        x0 = 46 if tuning.x0 is None else tuning.x0
        shared = [s for s in range(n) if copies[s] == 1]
        rest = sorted((s for s in range(n) if copies[s] > 1), key=lambda s: load[s])
        shared += rest[: ROWS - len(shared)]
        rest = sorted((s for s in rest if s not in shared), key=lambda s: -load[s])
        columns = {
            -1: rest[:ROWS],
            1: rest[ROWS::2],
            2: rest[ROWS + 1 :: 2],
            4: sorted(shared, key=lambda s: -load[s]),
            6: rest[ROWS + 1 :: 2],
            7: rest[ROWS::2],
            9: rest[:ROWS],
        }
        corridors = [x0, x0 + 3, x0 + 5, x0 + 8]
        sees = {-1: [0], 1: [0], 2: [1], 4: [1, 2], 6: [2], 7: [3], 9: [3]}
        rings = [(0, 1), (2, 3)]
        outer = {-1: -1, 9: 1}
    by_corridor: list[dict[int, tuple[Cell, Cell]]] = [{} for _ in corridors]
    for dx, skus in columns.items():
        assert len(skus) == ROWS, (dx, len(skus))
        for k, s in enumerate(skus):
            cell = (x0 + dx, BOTTOM - 1 - k)
            out.slot_sku[cell] = s
            if dx in outer:
                out.open_side[cell] = outer[dx]
            for j in sees[dx]:
                by_corridor[j][s] = ((corridors[j], cell[1]), cell)
    for a, b in rings:
        out.reach.append({**by_corridor[a], **by_corridor[b]})
        out.down.append(corridors[a])
        out.up.append(corridors[b])
        assert len(out.reach[-1]) == n
    # Resting cells on row 0, never side by side, so nobody walks through one.
    mid = (corridors[0] + corridors[-1]) // 2
    xs = [x for x in range(corridors[0] - 9, min(60, corridors[-1] + 10)) if (x - x0) % 2 == 1]
    out.pockets = sorted(((x, 0) for x in xs), key=lambda c: abs(c[0] - mid))
    lanes = {x0 - 3, x0 - 2, corridors[-1] + 2, corridors[-1] + 3}  # kept clear down to the bottom row
    out.staging = [(x, y) for y in STAGING_ROWS for x in range(59, 3, -1) if x not in lanes]
    return out


def staged(wl: Worklist, tuning: Tuning) -> Worklist:
    """The same orders with setup already done: one pallet of the right SKU in every slot,
    the rest in the staging rows (nearest the ring first), and the robots on row 0."""
    lay = lay_out(wl, tuning)
    spare = {s: list(ps) for s, ps in wl.pallets_by_sku.items()}
    where: dict[int, Cell] = {}
    for cell, s in lay.slot_sku.items():
        where[spare[s].pop().id] = cell
    mid = lay.down[0] + 1
    free = sorted(lay.staging, key=lambda c: abs(c[0] - mid) + c[1])
    load = {s: wl.total_demand[s] / wl.sku_capacities[s] for s in range(wl.num_skus)}
    left = sorted((p for ps in spare.values() for p in ps), key=lambda p: -load[p.sku])
    for p, cell in zip(left, free, strict=False):
        where[p.id] = cell
    assert len(where) == len(wl.pallets)
    pallets = tuple(Pallet(p.id, Position(*where[p.id]), p.sku) for p in wl.pallets)
    robots = tuple(Robot(r.id, Position(*lay.pockets[r.id])) for r in wl.robots)
    return Worklist(robots, wl.sku_capacities, pallets, wl.orders)


class Solver:
    def __init__(self, wl: Worklist, tuning: Tuning | None = None, lay: Layout | None = None) -> None:
        self.wl = wl
        self.tuning = tuning or Tuning()
        # The layout depends on the orders' demand, so a caller that changes the orders
        # after staging must pass the layout the pallets were staged for.
        self.lay = lay or lay_out(wl, self.tuning)
        self.fleet = Fleet(
            robot_cell=[tuple(r.position) for r in wl.robots],
            free_at=[0] * len(wl.robots),
            pallet_cell=[tuple(p.position) for p in wl.pallets],
        )
        self.fleet.shelf = frozenset(self.fleet.pallet_cell)
        at = {tuple(p.position): p.id for p in wl.pallets}
        self.in_slot: dict[Cell, int] = {}  # slot -> the pallet standing in it
        for cell, s in self.lay.slot_sku.items():
            assert cell in at and wl.pallets[at[cell]].sku == s, f"slot {cell} is not set up"
            self.in_slot[cell] = at[cell]
        self.cap = [wl.sku_capacities[p.sku] for p in wl.pallets]
        self.stock = list(self.cap)  # what is left after every committed pick
        self.waiting = list(range(len(wl.orders)))
        self.items = [tuple(Counter(o.skus).items()) for o in wl.orders]
        self.size = [len(o.skus) for o in wl.orders]
        self.sleep = [0] * len(wl.robots)
        self.fulfilled = 0
        self.done_at = 0
        self.now = 0

    # -- picking ---------------------------------------------------------------

    def _stops(self, order: int, ring: int) -> list[tuple[Cell, Cell, int]]:
        """(standing cell, pallet cell, how many) for one lap: down the west corridor, up the east."""
        reach = self.lay.reach[ring]
        down_x = self.lay.down[ring]
        down, up = [], []
        for s, n in self.items[order]:
            stand, cell = reach[s]
            (down if stand[0] == down_x else up).append((stand, cell, n))
        down.sort(key=lambda st: st[0][1])
        up.sort(key=lambda st: -st[0][1])
        return down + up

    def _lap(self, robot: int, now: int, order: int, ring: int) -> Chain | None:
        """One order planned start to finish, or None if it can't be planned now."""
        stops = self._stops(order, ring)
        if not self.tuning.endless and any(self.stock[self.in_slot[cell]] < n for _, cell, n in stops):
            return None
        chain = Chain(self.fleet, robot, now)
        try:
            for stand, cell, n in stops:
                chain.walk_to(stand, stay=n)
                for _ in range(n):
                    chain.act("pick", cell)
            near = sorted(self.lay.pockets, key=lambda c: abs(c[0] - self.lay.up[ring]))[:8]
            chain.walk(near, stay=1, forever=True)
            chain.act("fulfill", (0, 0))
        except NoPlan:
            return None
        return chain

    def _pick(self, robot: int, now: int) -> bool:
        best = None
        for order in self.waiting[: self.tuning.look]:
            for ring in range(len(self.lay.reach)):
                chain = self._lap(robot, now, order, ring)
                if chain is None:
                    continue
                cost = chain.t - self.size[order]  # everything but the picks themselves
                if best is None or cost < best[0]:
                    best = (cost, chain, order, ring)
        if best is None:
            return False
        _, chain, order, ring = best
        chain.commit()
        self.waiting.remove(order)
        for _, cell, n in self._stops(order, ring):
            self.stock[self.in_slot[cell]] -= n
        self.fulfilled += 1
        self.done_at = max(self.done_at, chain.t)
        return True

    # -- the clock -------------------------------------------------------------

    def solve(self) -> Fleet:
        f = self.fleet
        robots = range(len(self.wl.robots))
        now, idle_since = self.now, 0
        while self.waiting:
            for r in robots:
                if f.free_at[r] > now or self.sleep[r] > now:
                    continue
                if self._pick(r, now):
                    idle_since = now
                else:
                    self.sleep[r] = now + self.tuning.nap
            if now - idle_since > 600 and all(f.free_at[r] <= now for r in robots):
                raise RuntimeError(f"stuck at timestep {now}: {self.fulfilled} orders done")
            now = max(now + 1, min(max(f.free_at[r], self.sleep[r]) for r in robots))
        self.now = now
        f.cutoff = self.done_at
        return f


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fleet.rings", description=__doc__.split("\n")[0])
    ap.add_argument("--worklist", type=Path, default=Path("worklists/BIG_ORDER.txt"))
    ap.add_argument("--out", type=Path, default=Path("solutions"))
    ap.add_argument("--rings", type=int, choices=(1, 2), default=1)
    ap.add_argument("--look", type=int, default=4)
    ap.add_argument("--endless", action="store_true", help="pallets never run out (a bound)")
    args = ap.parse_args(argv)
    tuning = Tuning(rings=args.rings, look=args.look, endless=args.endless)
    wl = staged(load_worklist(args.worklist), tuning)
    solver = Solver(wl, tuning)
    solver.solve()
    if args.endless:  # the referee has to be told the same lie
        wl = Worklist(wl.robots, tuple(10**6 for _ in wl.sku_capacities), wl.pallets, wl.orders)
    args.out.mkdir(parents=True, exist_ok=True)
    name = f"rings-{args.rings}{'_endless' if args.endless else ''}"
    (args.out / f"{name}_worklist.txt").write_text(dump_worklist(wl))
    (args.out / f"{name}_{solver.done_at}.txt").write_text(solver.fleet.solution_text())
    moves = sum(1 for a in solver.fleet.done_actions() if a[2] == "move")
    orders = len(wl.orders)
    print(
        f"{solver.done_at} timesteps (setup not included); per order: {moves / orders:.1f} moves, "
        f"{(solver.done_at * len(wl.robots) - len(solver.fleet.done_actions())) / orders:.1f} idle; "
        f"{solver.fleet.searches} path searches -> {args.out}/{name}_{solver.done_at}.txt"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
