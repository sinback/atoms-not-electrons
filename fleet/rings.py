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

Where this is:
- Setup is not built. `staged` returns the Big Order with every pallet already in its slot,
  in a lot beside the ring, or in the staging rows, and the solver starts from that.
- One ring refills its outer columns for real: robot 4 pushes a full spare into an empty
  slot, and once the old pallet is picked empty it takes that to the bottom row and parks
  it as the next spare. The enclosed columns are still treated as endless
  (`Tuning.inner_endless`), and the referee is told the same (`Solver.referee_worklist`).
- Two rings pick, but don't refill yet.

See docs/analysis/04-comb-bound.md for how the layout was chosen, and
`fleet/analysis/comb_toy.py` for the toy the numbers there came from.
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
    lead: int = 90  # bring a spare when the standing stock would last about this many timesteps
    dregs: int = 2  # a pallet holding fewer than this, with a fuller one standing, is taken away
    inner_endless: bool = True  # NOT YET BUILT: pallets in the enclosed columns never run out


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
    # One ring only, for refilling. Keyed by side: -1 is the west outer column, +1 the east.
    spare_slots: dict[int, list[Cell]] = field(default_factory=dict)  # empty slots a new pallet can go in
    lots: dict[int, list[Cell]] = field(default_factory=dict)  # where full spares wait, best first
    stand: dict[Cell, Cell] = field(default_factory=dict)  # slot -> where a robot stands to pick it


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
    for reach in out.reach:
        for stand, cell in reach.values():
            out.stand[cell] = stand
    if tuning.rings == 1:
        # Beside each outer column: two columns of floor the runner drives on, then a column
        # where spares wait (the lot), then two more columns of floor to reach them from.
        for side, xs in ((-1, x0 - 1), (1, x0 + 4)):
            corner = (xs, BOTTOM)  # seen from the corner of the lap, so it costs no walking
            under = (xs - side, BOTTOM + 1)  # below that corner; pushed in along row 28
            out.spare_slots[side] = [corner, under]
            out.stand[corner] = out.stand[under] = (xs - side, BOTTOM)
            out.open_side[corner] = out.open_side[under] = side
            # Spares wait in line with the outer column, below it: nine cells a short drive
            # from both the bottom row and the lowest slots. The rest wait in a column further
            # out, lowest first. Rows 28 and 29 stay clear so the runner can cross.
            under_ring = [(xs, y) for y in range(BOTTOM + 3, 39)]
            rows = [*range(BOTTOM + 3, 39), *range(BOTTOM - 1, TOP - 1, -1)]
            out.lots[side] = under_ring + [(xs + 3 * side, y) for y in rows]
        out.staging = [(x, y) for y in STAGING_ROWS for x in range(40, 3, -1)]
    else:
        lanes = {x0 - 3, x0 - 2, corridors[-1] + 2, corridors[-1] + 3}  # kept clear to the bottom row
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
    for side, lot in lay.lots.items():  # the busiest outer SKUs' spares wait lowest in their side's lot
        mine = [s for c, s in lay.slot_sku.items() if lay.open_side.get(c) == side]
        waiting = sorted((p for s in mine for p in spare[s]), key=lambda p: -load[p.sku])
        for p, cell in zip(waiting, lot, strict=False):
            where[p.id] = cell
            spare[p.sku].remove(p)
    left = sorted((p for ps in spare.values() for p in ps), key=lambda p: -load[p.sku])
    for p, cell in zip(left, free, strict=False):
        where[p.id] = cell
    assert len(where) == len(wl.pallets)
    pallets = tuple(Pallet(p.id, Position(*where[p.id]), p.sku) for p in wl.pallets)
    robots = tuple(Robot(r.id, Position(*lay.pockets[r.id])) for r in wl.robots)
    return Worklist(robots, wl.sku_capacities, pallets, wl.orders)


RUNNER = 4  # the robot that brings spares and takes empties to the bottom row


class Solver:
    def __init__(self, wl: Worklist, tuning: Tuning | None = None, lay: Layout | None = None) -> None:
        self.wl = wl
        self.tuning = tuning or Tuning()
        # The layout depends on the orders' demand, so a caller that changes the orders
        # after staging must pass the layout the pallets were staged for.
        self.lay = lay or lay_out(wl, self.tuning)
        lay = self.lay
        self.fleet = Fleet(
            robot_cell=[tuple(r.position) for r in wl.robots],
            free_at=[0] * len(wl.robots),
            pallet_cell=[tuple(p.position) for p in wl.pallets],
        )
        every_lot = {c for lot in lay.lots.values() for c in lot}
        every_spare_slot = {c for cells in lay.spare_slots.values() for c in cells}
        self.fleet.shelf = frozenset({*self.fleet.pallet_cell, *every_lot, *every_spare_slot})
        self.sku = [p.sku for p in wl.pallets]
        self.cap = [wl.sku_capacities[p.sku] for p in wl.pallets]
        self.stock = list(self.cap)  # what is left after every committed pick
        at = {tuple(p.position): p.id for p in wl.pallets}
        self.place: dict[int, Cell] = {}  # pallet -> the slot it stands in
        self.standing: dict[int, list[int]] = {s: [] for s in range(wl.num_skus)}  # per ring 0 SKU
        self.by_ring: list[dict[int, list[int]]] = []  # ring -> SKU -> pallets standing for it
        for reach in lay.reach:
            mine: dict[int, list[int]] = {}
            for s, (_, cell) in reach.items():
                assert cell in at and self.sku[at[cell]] == s, f"slot {cell} is not set up"
                mine[s] = [at[cell]]
                self.place[at[cell]] = cell
            self.by_ring.append(mine)
        self.ready_at = [0] * len(wl.pallets)  # first timestep a standing pallet can be picked
        self.last_pick = [-1] * len(wl.pallets)  # latest committed pick
        self.retiring: set[int] = set()  # standing, but no new picks: waiting to be taken away
        self.endless_skus: set[int] = set()
        if self.tuning.inner_endless and not self.tuning.endless:
            self.endless_skus = {s for c, s in lay.slot_sku.items() if c not in lay.open_side}
        self.side: dict[int, int] = {}  # pallet -> the side of the ring it lives on
        self.parked: dict[int, list[int]] = {s: [] for s in range(wl.num_skus)}  # full spares in a lot
        self.lot_free = {side: list(lot) for side, lot in lay.lots.items()}
        for side, lot in lay.lots.items():
            for cell in lot:
                if cell in at:
                    self.parked[self.sku[at[cell]]].append(at[cell])
                    self.side[at[cell]] = side
                    self.lot_free[side].remove(cell)
        for cell, side in lay.open_side.items():
            if cell in at:
                self.side[at[cell]] = side
        self.slot_free = {side: list(cells) for side, cells in lay.spare_slots.items()}
        self.left = Counter(wl.total_demand)  # demand not yet committed as picks
        self.rate = {s: n / 26000 for s, n in wl.total_demand.items()}  # units a timestep, roughly
        self.most = Counter()  # the most any one order needs of each SKU
        for o in wl.orders:
            for s, n in Counter(o.skus).items():
                self.most[s] = max(self.most[s], n)
        self.waiting = list(range(len(wl.orders)))
        self.items = [tuple(Counter(o.skus).items()) for o in wl.orders]
        self.size = [len(o.skus) for o in wl.orders]
        self.sleep = [0] * len(wl.robots)
        self.fulfilled = 0
        self.done_at = 0
        self.now = 0
        self.brought = self.taken = self.direct = 0  # spares brought, empties refilled, refilled in place
        self.refilling = not self.tuning.endless and self.tuning.rings == 1

    def referee_worklist(self) -> Worklist:
        """The worklist the referee must be given to accept this run: the same one, except that
        any SKU the solver treated as never running out is given a huge capacity."""
        lie = set(range(self.wl.num_skus)) if self.tuning.endless else self.endless_skus
        caps = tuple(10**6 if s in lie else c for s, c in enumerate(self.wl.sku_capacities))
        return Worklist(self.wl.robots, caps, self.wl.pallets, self.wl.orders)

    # -- picking ---------------------------------------------------------------

    def _choose(self, ring: int, sku: int, n: int) -> int | None:
        """The standing pallet to take `n` of `sku` from: the emptiest that has enough."""
        best = None
        for p in self.by_ring[ring][sku]:
            if p in self.retiring:
                continue
            if sku in self.endless_skus or self.tuning.endless:
                return p
            if self.stock[p] >= n and (best is None or self.stock[p] < self.stock[best]):
                best = p
        return best

    def _stops(self, order: int, ring: int) -> list[tuple[Cell, Cell, int, int]] | None:
        """(standing cell, pallet cell, how many, pallet) for one lap, in walking order: down the
        west corridor, round the bottom, up the east. None if some SKU is short."""
        down_x = self.lay.down[ring]
        stops = []
        for s, n in self.items[order]:
            p = self._choose(ring, s, n)
            if p is None:
                return None
            cell = self.place[p]
            stops.append((self.lay.stand[cell], cell, n, p))
        stops.sort(key=lambda st: st[0][1] if st[0][0] == down_x else 100 - st[0][1])
        return stops

    def _lap(self, robot: int, now: int, order: int, ring: int) -> tuple[Chain, list] | None:
        """One order planned start to finish, or None if it can't be planned now."""
        stops = self._stops(order, ring)
        if stops is None:
            return None
        chain = Chain(self.fleet, robot, now)
        try:
            for stand, cell, n, p in stops:
                chain.walk_to(stand, stay=n)
                if chain.t < self.ready_at[p]:
                    chain.wait_until(self.ready_at[p])
                    if not chain.can_stay(n):
                        return None
                for _ in range(n):
                    chain.act("pick", cell)
            near = sorted(self.lay.pockets, key=lambda c: abs(c[0] - self.lay.up[ring]))[:8]
            chain.walk(near, stay=1, forever=True)
            chain.act("fulfill", (0, 0))
        except NoPlan:
            return None
        return chain, stops

    def _pick(self, robot: int, now: int) -> bool:
        best = None
        for order in self.waiting[: self.tuning.look]:
            for ring in range(len(self.lay.reach)):
                planned = self._lap(robot, now, order, ring)
                if planned is None:
                    continue
                cost = planned[0].t - self.size[order]  # everything but the picks themselves
                if best is None or cost < best[0]:
                    best = (cost, *planned, order, ring)
        if best is None:
            return False
        _, chain, stops, order, ring = best
        picked_at = {cell: t for t, kind, cell in chain.acts if kind == "pick"}  # the last pick of each
        chain.commit()
        self.waiting.remove(order)
        for _, cell, n, p in stops:
            self.stock[p] -= n
            self.left[self.sku[p]] -= n
            self.last_pick[p] = max(self.last_pick[p], picked_at[cell])
            self._maybe_retire(ring, p)
        self.fulfilled += 1
        self.done_at = max(self.done_at, chain.t)
        return True

    def _maybe_retire(self, ring: int, p: int) -> None:
        """Stop picking from a nearly empty pallet once a fuller one of its SKU stands."""
        others = [q for q in self.by_ring[ring][self.sku[p]] if q != p and q not in self.retiring]
        if others and self.stock[p] < self.tuning.dregs:
            self.retiring.add(p)

    # -- refilling (one ring) ----------------------------------------------------
    #
    # A pallet is never taken out of the ring while it is the only one of its SKU: with one
    # ring that would stop every robot whose order needs it. A full spare is pushed into an
    # empty slot first, the old pallet is picked down to nothing, and only then is it pulled
    # out, refilled on the bottom row and parked as the next spare. Each side keeps the same
    # number of empty slots throughout: a slot emptied on one side is that side's next one.

    def _beside(self, cell: Cell) -> Cell:
        """Where the runner stands to push a pallet into `cell`, or pull it out."""
        return (cell[0] + self.lay.open_side[cell], cell[1])

    def _low(self, sku: int) -> float:
        return self.rate[sku] * self.tuning.lead + self.most[sku]

    def _have(self, sku: int) -> int:
        return sum(self.stock[p] for p in self.by_ring[0][sku] if p not in self.retiring)

    def _bring(self, now: int) -> bool:
        """Push a full spare of the SKU that will run out soonest into an empty slot."""
        wanted = []
        for s, parked in self.parked.items():
            if s in self.endless_skus or not parked:
                continue
            have = self._have(s)
            if have < self._low(s) and self.left[s] > have:
                wanted.append((have / self.rate[s], s))
        for _, s in sorted(wanted):
            p = self.parked[s][0]
            side = self.side[p]
            if not self.slot_free[side]:
                self._make_room(side)
                continue
            slot = max(self.slot_free[side], key=lambda c: c[1])  # the lowest: nearest the bottom row
            lot_cell = self.fleet.pallet_cell[p]
            chain = Chain(self.fleet, RUNNER, now)
            try:
                chain.walk_to((lot_cell[0] + side, lot_cell[1]))
                chain.dock(p)
                chain.walk_to(self._beside(slot))
                chain.leave_here(p)
            except NoPlan:
                continue
            chain.commit()
            self.parked[s].remove(p)
            self.lot_free[side].append(lot_cell)
            self.lot_free[side].sort(key=self.lay.lots[side].index)
            self.slot_free[side].remove(slot)
            self.place[p] = slot
            self.ready_at[p] = chain.t
            self.by_ring[0][s].append(p)
            for q in self.by_ring[0][s]:
                self._maybe_retire(0, q)
            self.brought += 1
            return True
        return False

    def _make_room(self, side: int) -> None:
        """A spare is wanted on this side and every slot is taken: give up on the emptiest
        pallet that has a fuller one of its SKU standing. What it still holds isn't lost,
        only refilled a little early."""
        doubled = [
            p
            for s, standing in self.by_ring[0].items()
            for p in standing
            if self.side.get(p) == side
            and p not in self.retiring
            and any(q != p and q not in self.retiring for q in standing)
        ]
        if doubled and not any(self.side[p] == side for p in self.retiring):
            self.retiring.add(min(doubled, key=lambda p: self.stock[p]))

    def _take(self, now: int) -> bool:
        """Pull out a pallet nobody picks from any more, refill it, and park it as a spare."""
        for p in sorted(self.retiring, key=lambda p: self.last_pick[p]):
            side = self.side[p]
            if not self.lot_free[side]:
                continue
            slot = self.place[p]
            lot_cell = self.lot_free[side][0]
            chain = Chain(self.fleet, RUNNER, now)
            try:
                chain.walk_to(self._beside(slot))
                chain.wait_until(self.last_pick[p] + 1)
                chain.dock(p)
                chain.walk_to((slot[0] + 2 * side, 39))
                chain.walk_to((lot_cell[0] + side, lot_cell[1]))
                chain.leave_here(p)
            except NoPlan:
                continue
            chain.commit()
            s = self.sku[p]
            self.retiring.remove(p)
            self.by_ring[0][s].remove(p)
            del self.place[p]
            self.slot_free[side].append(slot)
            self.lot_free[side].remove(lot_cell)
            self.stock[p] = self.cap[p]
            self.parked[s].append(p)
            self.taken += 1
            return True
        return False

    def _refill_in_place(self, now: int) -> bool:
        """A SKU with no spare: take its one pallet to the bottom row and straight back.
        While it is away no order that needs it can pass, so this is left as late as it can be."""
        for s, standing in self.by_ring[0].items():
            if s in self.endless_skus or self.parked[s] or len(standing) != 1:
                continue
            p = standing[0]
            if p not in self.side or self.stock[p] >= self.most[s] or self.left[s] <= self.stock[p]:
                continue
            slot, side = self.place[p], self.side[p]
            chain = Chain(self.fleet, RUNNER, now)
            try:
                chain.walk_to(self._beside(slot))
                chain.wait_until(self.last_pick[p] + 1)
                chain.dock(p)
                chain.walk_to((slot[0] + 2 * side, 39))
                chain.walk_to(self._beside(slot))
                chain.leave_here(p)
            except NoPlan:
                continue
            chain.commit()
            self.stock[p] = self.cap[p]
            self.ready_at[p] = chain.t
            self.direct += 1
            return True
        return False

    def _run(self, now: int) -> bool:
        return self._bring(now) or self._take(now) or self._refill_in_place(now)

    # -- the clock -------------------------------------------------------------

    def solve(self) -> Fleet:
        f = self.fleet
        robots = range(len(self.wl.robots))
        now, idle_since = self.now, 0
        while self.waiting:
            for r in robots:
                if f.free_at[r] > now or self.sleep[r] > now:
                    continue
                if self._run(now) if (self.refilling and r == RUNNER) else self._pick(r, now):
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
    wl = solver.referee_worklist()
    args.out.mkdir(parents=True, exist_ok=True)
    name = f"rings-{args.rings}{'_endless' if args.endless else ''}"
    (args.out / f"{name}_worklist.txt").write_text(dump_worklist(wl))
    (args.out / f"{name}_{solver.done_at}.txt").write_text(solver.fleet.solution_text())
    moves = sum(1 for a in solver.fleet.done_actions() if a[2] == "move")
    orders = len(wl.orders)
    if solver.refilling:
        print(
            f"spares brought {solver.brought}, empties refilled {solver.taken}, refilled in place "
            f"{solver.direct}; enclosed pallets endless: {solver.tuning.inner_endless}"
        )
    print(
        f"{solver.done_at} timesteps (setup not included); per order: {moves / orders:.1f} moves, "
        f"{(solver.done_at * len(wl.robots) - len(solver.fleet.done_actions())) / orders:.1f} idle; "
        f"{solver.fleet.searches} path searches -> {args.out}/{name}_{solver.done_at}.txt"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
