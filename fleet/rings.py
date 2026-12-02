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

With two rings (`--rings 2`), two whole rings stand side by side, three cells apart, so
that every outer column has open floor beside it. Ring A stands every SKU; ring B every SKU
that has a second pallet. Nothing is spare: a low pallet is taken to the bottom row and
brought straight back while the other ring's stands in for it. 200 pallets stand.

Where this is (one ring: a whole run from the real Big Order passes the referee):
- Setup is as plain as it can be (`Solver._haul`): one pallet a trip from its rack to its
  slot or its side's lot. A pallet nobody needs yet stays in its rack. Nothing is tuned.
  `staged` skips it: the same worklist with every hauled pallet already in place.
- All five robots pick. Refilling is done by whichever robot is at the bottom of its lap:
  it leaves the ring there, does one job, and carries on up (`Solver._job`).
- The busiest SKUs stand twice (`Tuning.doubles`); an empty one goes to the bottom row and
  straight back to its own slot. For the other outer SKUs a full spare is pushed into an
  empty slot first, and the old pallet leaves once it is picked empty, on the trip that
  next brings a spare to its side if it can wait.
- Enclosed columns are replaced through the outer slot in the same row (`Solver._dig`).
- Two rings: a whole run from the real Big Order passes the referee too. The rings stand
  where the last rack is, so setup first moves that rack's pallets three cells aside
  (`Solver._clear`), then fills every corridor from both ends, two pallets a trip
  (`Solver._zip`). Four single-pallet SKUs stand at the top of the gap between the rings.

See docs/analysis/04-comb-bound.md for how the layout was chosen, and
`fleet/analysis/comb_toy.py` for the toy the numbers there came from.
"""

from __future__ import annotations

import argparse
import copy
import math
import random
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from fleet.core import INF, WIDTH, Cell, Chain, Fleet, NoPlan
from warehouse import dump_worklist, load_worklist
from warehouse.model import Pallet, Position, Robot, Worklist

TOP = 2  # y of the first pallet in each column; rows above are free
ROWS = 25
TURN_ROW = 20  # rows 17 to 22 have no racks: room to let go of a pallet and walk round it
RACK_WEST = (10, 17, 24, 31, 38, 45)  # rack columns reached from their west; the others, from their east


@dataclass(frozen=True)
class Tuning:
    """Every number that was chosen rather than derived."""

    rings: int = 1
    x0: int | None = None  # x of the first ring's west corridor
    look: int = 4  # waiting orders a free robot chooses among
    endless: bool = False  # pallets never run out: for bounds only
    nap: int = 2  # timesteps a robot that couldn't plan waits before trying again
    doubles: int = 8  # one ring: how many of the busiest SKUs stand twice
    # Two rings: how many cells of floor between them. Two is better than three by 244 (standard
    # error 31) on 24 paired seeds, and by as much again after the checkpoint search.
    gap: int = 2
    rows: int = ROWS  # two rings: slots in each column. 25 is the fewest that hold every SKU.
    singles_at_gap: bool = True  # two rings: four single-pallet SKUs stand where both rings pass
    setup_only: bool = False  # stop when setup is done; the score is then when the last haul ends
    nudges: tuple = ()  # (timestep, nudge) pairs from the checkpoint search: see `Solver.apply`
    seed: int | None = None  # shuffles the order the orders are offered in: for comparing settings fairly
    patience: int = 1  # finished pallets a side may hold before one is taken away on a trip of its own
    lead: int = 150  # bring a spare when the standing stock would last about this many timesteps
    due: float = 1.5  # a refilled pallet goes straight back if stock is under this many times `lead`'s worth
    dregs: int = 2  # a pallet holding fewer than this, with a fuller one standing, is taken away
    inner_endless: bool = False  # for bounds: pallets in the enclosed columns never run out


@dataclass
class Layout:
    """Which SKU stands in which cell, and where a robot stands to pick it."""

    slot_sku: dict[Cell, int] = field(default_factory=dict)
    # per ring: SKU -> (standing cell, pallet cell), and the ring's two corridors
    reach: list[dict[int, tuple[Cell, Cell]]] = field(default_factory=list)
    down: list[int] = field(default_factory=list)
    up: list[int] = field(default_factory=list)
    pockets: list[Cell] = field(default_factory=list)
    open_side: dict[Cell, int] = field(default_factory=dict)  # outer slots: dx towards open floor
    # One ring only, for refilling. Keyed by side: -1 is the west outer column, +1 the east.
    spare_slots: dict[int, list[Cell]] = field(default_factory=dict)  # empty slots a new pallet can go in
    lots: dict[int, list[Cell]] = field(default_factory=dict)  # where full spares wait, best first
    stand: dict[Cell, Cell] = field(default_factory=dict)  # slot -> where a robot stands to pick it
    # slot or lot cell -> where a robot stands to put a pallet in
    push_from: dict[Cell, Cell] = field(default_factory=dict)
    bottom: int = TOP + ROWS  # the row robots cross under the columns
    ring_of: dict[Cell, int] = field(default_factory=dict)  # slot -> which ring it belongs to (-1: both)
    shared: dict[Cell, int] = field(default_factory=dict)  # two rings: slots at the top of the gap
    footprint: tuple[int, int, int] | None = None  # (west x, east x, lowest row) the rings need clear
    hold: dict[int, list[Cell]] = field(
        default_factory=dict
    )  # two rings: where cleared pallets wait, by facing
    dump: list[Cell] = field(default_factory=list)  # where pallets in the way and not wanted are put
    doubles: set[int] = field(default_factory=set)  # SKUs that stand twice (one ring)
    junk: list[Cell] = field(default_factory=list)  # where pallets that are finished with are left
    lot_sku: dict[Cell, int] = field(default_factory=dict)  # lot cell -> the SKU whose spare starts there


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
        # The busiest SKUs stand twice, in two outer slots of their own. One is picked from
        # while the other waits full, so the empty one can go to the bottom row and come
        # straight back to its own slot: one trip, no spare to fetch, and nobody waits.
        # Every four of them make the ring a row longer.
        rows = math.ceil((n + tuning.doubles) / 4)
        outer_skus = 2 * rows - tuning.doubles
        # A single-pallet SKU that runs out has no spare: it can only be refilled in place,
        # which is possible in an outer column and not in an enclosed one. Trade places with
        # the calmest outer SKUs.
        for s in [s for s in by_load[outer_skus:] if copies[s] == 1 and load[s] > 1]:
            calm = max(k for k in range(outer_skus) if copies[by_load[k]] > 1)
            k = by_load.index(s)
            by_load[calm], by_load[k] = by_load[k], by_load[calm]
        by_load[:outer_skus] = sorted(by_load[:outer_skus], key=lambda s: -load[s])
        out.doubles = set([s for s in by_load[:outer_skus] if copies[s] > 1][: tuning.doubles])
        west: list[int] = []
        east: list[int] = []
        for s in by_load[:outer_skus]:  # busiest lowest, a doubled SKU's two slots together
            shorter = west if len(west) <= len(east) else east
            shorter.extend([s, s] if s in out.doubles else [s])
        columns = {-1: west, 4: east, 1: by_load[outer_skus::2], 2: by_load[outer_skus + 1 :: 2]}
        corridors = [x0, x0 + 3]
        sees = {-1: [0], 1: [0], 2: [1], 4: [1]}
        rings = [(0, 1)]
        outer = {-1: -1, 4: 1}
    else:
        # Two whole rings side by side, three cells apart. Ring A stands every SKU. Ring B
        # stands every SKU that has a second pallet, and in its five slots left over a third
        # pallet of the busiest SKUs that have one. Nothing is spare: a low pallet goes to
        # the bottom row and comes back while the other ring's stands in for it.
        # As far east as the floor allows. With a two-cell gap that is one column further than
        # with three, and better by 60 (standard error 27) on 48 paired seeds: setup is shorter.
        x0 = (45 if tuning.gap == 2 else 44) if tuning.x0 is None else tuning.x0
        rows = tuning.rows
        by_load = sorted(range(n), key=lambda s: -load[s])
        # Four of the five single-pallet SKUs stand at the top of the gap, where robots of
        # both rings pass on the row above: two in the gap's outer cells and two on row 0
        # over them. The gap's middle column stays clear, as their way down to the bottom
        # row. With all five in ring A, three orders in four could only be picked there.
        # The least ordered single stays in ring A.
        singles = sorted((s for s in range(n) if copies[s] == 1), key=lambda s: -wl.total_demand[s])
        # A gap three cells wide takes four: its middle column is the way down for the two on
        # row 0. A gap two cells wide takes two, each over its own column.
        g = tuning.gap
        b = 5 + g  # ring B's columns start this far east of ring A's west corridor
        if g == 3:
            top_of_gap = [(x0 + 5, TOP), (x0 + 7, TOP), (x0 + 5, 0), (x0 + 7, 0)]
        else:
            top_of_gap = [(x0 + 5, TOP), (x0 + 6, TOP)]
        if tuning.singles_at_gap:
            out.shared = dict(zip(top_of_gap, singles, strict=False))
        twos = [s for s in by_load if copies[s] > 1]
        threes = [s for s in twos if copies[s] > 2]
        # The top slot of each outer column that faces the gap is left empty: a robot can't
        # stand beside it to pull a pallet out, because a single stands there.
        lost = 1 if out.shared else 0
        n_outer = 2 * rows - lost
        ring_a = [s for s in by_load if s not in out.shared.values()]
        extra_a = threes[: 4 * rows - lost - len(ring_a)]  # a second pallet of these in ring A
        ring_a = sorted(ring_a + extra_a, key=lambda s: -load[s])
        for s in [s for s in ring_a[n_outer:] if copies[s] == 1 and load[s] > 1]:
            calm = max(k for k in range(n_outer) if copies[ring_a[k]] > 1)  # see the one-ring case
            k = ring_a.index(s)
            ring_a[calm], ring_a[k] = ring_a[k], ring_a[calm]
        ring_a[:n_outer] = sorted(ring_a[:n_outer], key=lambda s: -load[s])
        extra = [s for s in threes if s not in extra_a][: 4 * rows - lost - len(twos)]
        b_outer = sorted(twos[: n_outer - len(extra)] + extra, key=lambda s: -load[s])
        b_inner = twos[n_outer - len(extra) :]
        # Which of a pair of columns a SKU stands in makes no difference to picking, so it is
        # chosen for setup: a slot west of its corridor is filled by a robot holding the pallet
        # on its west side, which is how a pallet from the east face of a rack comes out, and
        # the other way about. A pallet that faces the wrong way has to be turned round.
        faces = {s: Counter(natural_side(p.position) for p in wl.pallets_by_sku[s]) for s in range(n)}

        def split(skus: list[int], west: int, east: int) -> tuple[list[int], list[int]]:
            """Share `skus` (busiest first) between a west-of-corridor column of `west` slots
            and an east-of-corridor one of `east`, each to the side its pallets face if there
            is room, keeping the busiest lowest in both."""
            cols: dict[int, list[int]] = {-1: [], 1: []}
            room = {-1: west, 1: east}
            for s in skus:
                side = max((-1, 1), key=lambda side: (room[side] > 0, faces[s][side], room[side]))
                cols[side].append(s)
                room[side] -= 1
                faces[s][side] -= 1
            return cols[-1], cols[1]

        a_out, a_in = ring_a[:n_outer], ring_a[n_outer:]
        columns = {}
        columns[-1], columns[4] = split(a_out, len(a_out) - len(a_out) // 2, len(a_out) // 2)
        columns[2], columns[1] = split(a_in, len(a_in) // 2, len(a_in) - len(a_in) // 2)
        columns[b], columns[b + 5] = split(b_outer, len(b_outer) // 2, len(b_outer) - len(b_outer) // 2)
        columns[b + 3], columns[b + 2] = split(b_inner, len(b_inner) // 2, len(b_inner) - len(b_inner) // 2)
        corridors = [x0, x0 + 3, x0 + b + 1, x0 + b + 4]
        sees = {-1: [0], 1: [0], 2: [1], 4: [1], b: [2], b + 2: [2], b + 3: [3], b + 5: [3]}
        rings = [(0, 1), (2, 3)]
        outer = {-1: -1, 4: 1, b: -1, b + 5: 1}
    bottom = out.bottom = TOP + rows
    by_corridor: list[dict[int, tuple[Cell, Cell]]] = [{} for _ in corridors]
    for dx, skus in columns.items():
        assert len(skus) <= rows, (dx, len(skus))
        for k, s in enumerate(skus):
            cell = (x0 + dx, bottom - 1 - k)
            out.slot_sku[cell] = s
            out.stand[cell] = (corridors[sees[dx][0]], cell[1])
            out.ring_of[cell] = sees[dx][0] // 2
            if dx in outer:
                out.open_side[cell] = outer[dx]
            for j in sees[dx]:
                by_corridor[j][s] = ((corridors[j], cell[1]), cell)
    for a, b in rings:
        out.reach.append({**by_corridor[a], **by_corridor[b]})
        out.down.append(corridors[a])
        out.up.append(corridors[b])
    # Resting cells on row 0, never side by side, so nobody walks through one.
    mid = (corridors[0] + corridors[-1]) // 2
    xs = [x for x in range(corridors[0] - 9, min(60, corridors[-1] + 10)) if (x - x0) % 2 == 1]
    out.pockets = sorted(((x, 0) for x in xs), key=lambda c: abs(c[0] - mid))
    for cell in out.slot_sku:  # an enclosed pallet slides in along its column, from the corridor
        side = out.open_side.get(cell)
        out.push_from[cell] = (cell[0] + side, cell[1]) if side else out.stand[cell]
    for cell, s in out.shared.items():
        # Picked from the row above the rings. Pushed in from below: straight up the gap for
        # one in the gap; up the gap's middle and one step sideways for one on row 0.
        out.slot_sku[cell] = s
        out.ring_of[cell] = -1
        out.stand[cell] = (cell[0], 1)
        out.push_from[cell] = (cell[0], cell[1] + 1)
    out.pockets = [c for c in out.pockets if c not in out.slot_sku]
    if tuning.rings == 2:
        # In setup every slot of a ring is filled from its corridor (see `Solver._zip`).
        for cell in out.slot_sku:
            if cell not in out.shared:
                out.push_from[cell] = out.stand[cell]
        # The rings stand where the last rack is. Its pallets that no slot wants are moved to
        # a row below the racks, each pushed east into its cell.
        out.footprint = (corridors[0] - 4, corridors[-1] + 4, bottom + 2)
        # Where the pallets of the rack under the rings wait, by which way they face. One is
        # set down and later picked up from the same side. Beside the rings they wait in a
        # column, and each is stepped one column further out to be driven past the others
        # still waiting, which takes three columns of floor: west of ring A for those that
        # face west; for those that face east, the gap if it is three wide, else the floor
        # east of ring B if that is. Failing both, they wait three apart on the open rows
        # below the racks, further away, where each can leave without passing another.
        rows = range(TOP, bottom)
        east_edge = corridors[-1] + 1
        out.hold[1] = [(corridors[0] - 2, y) for y in rows]
        if tuning.gap >= 3:
            out.hold[-1] = [(corridors[1] + 2, y) for y in rows if y >= TOP + 2]
        elif east_edge + 3 < WIDTH:
            out.hold[-1] = [(east_edge + 1, y) for y in rows]
        else:
            out.hold[-1] = [(x, y) for y in (34, 36, 38) for x in range(corridors[0] - 3, WIDTH - 1, 3)]
        out.dump = [(x, y) for y in (35, 37, 33) for x in range(39, 12, -2)]
        for cell in out.dump:
            out.push_from[cell] = (cell[0] - 1, cell[1])
    if tuning.rings == 1:
        # Beside each outer column: two columns of floor the runner drives on, then somewhere
        # for spares to wait (a lot), reached from the side away from the ring.
        for side, xs in ((-1, x0 - 1), (1, x0 + 4)):
            corner = (xs, bottom)  # seen from the corner of the lap, so it costs no walking
            under = (xs - side, bottom + 1)  # below that corner; pushed in along row 28
            out.spare_slots[side] = [corner, under]
            out.stand[corner] = out.stand[under] = (xs - side, bottom)
            out.open_side[corner] = out.open_side[under] = side
            # Spares wait in line with the outer column, below it: nine cells a short drive
            # from both the bottom row and the lowest slots. The rest wait in a column further
            # out, lowest first. To the west that column stands beyond the last rack, in rows
            # the rack leaves open (but not the rows setup turns pallets round in), so nothing
            # in the rack has to move.
            under_ring = [(xs, y) for y in range(bottom + 3, 39)]
            if side == 1:
                further = [(xs + 3, y) for y in (*range(bottom + 3, 39), *range(bottom - 1, TOP - 1, -1))]
            else:
                # West, the last rack stands three cells out. Its column and the one three
                # further are used in the rows the rack leaves open, except two rows left
                # clear so that setup can still drive in from the west.
                low, top = range(38, 32, -1), range(6, 1, -1)
                further = [(xs - 3, y) for y in low] + [(xs - 6, y) for y in low]
                further += [(xs - 3, y) for y in (22, 21, 18, 17)]
                further += [(x, y) for x in (xs - 3, xs - 6) for y in top]
            out.lots[side] = under_ring + further
            for cell in (*out.spare_slots[side], *out.lots[side]):
                out.push_from[cell] = (cell[0] + side, cell[1])
            # The spares of this side's SKUs start in its lot, the busiest SKU's lowest.
            # Who starts in the lot: one spare for each of this side's outer SKUs, the busiest
            # lowest; then one for each enclosed SKU on this side that will need it; then
            # second spares while there is room. The rest stay in their racks.
            mine = {s for c, s in out.slot_sku.items() if out.open_side.get(c) == side}
            mine = sorted(mine - out.doubles, key=lambda s: -load[s])
            inner_x = xs - 2 * side
            inner = [s for c, s in out.slot_sku.items() if c[0] == inner_x and load[s] > 1]
            inner.sort(key=lambda s: -load[s])
            spares = [s for s in mine if copies[s] > 1] + inner + [s for s in mine if copies[s] > 2]
            # Three cells stay empty: a refilled pallet must always have somewhere to park.
            out.lot_sku.update(zip(out.lots[side][:-3], spares, strict=False))
        # Where an old enclosed pallet is left when its replacement came from a rack and so
        # freed no lot cell: against the last rack, pushed from the aisle west of it.
        out.junk = [(x0 - 6, y) for y in (*range(16, 6, -1), *range(23, 33))]
        for cell in out.junk:
            out.push_from[cell] = (cell[0] - 1, cell[1])
    return out


def targets(wl: Worklist, lay: Layout) -> dict[int, Cell]:
    """Where setup takes each pallet: one of the right SKU to every slot, and spares of the
    outer columns' SKUs to that side's lot. A pallet with no entry stays in
    its rack. Where there is a choice, a pallet is preferred that the robot can pull out of
    its rack already holding it on the side it must push from (no letting go and re-docking),
    then the nearest."""
    spare = {s: list(ps) for s, ps in wl.pallets_by_sku.items()}
    where: dict[int, Cell] = {}

    def give(cell: Cell, sku: int) -> None:
        want = cell[0] - lay.push_from[cell][0]
        best = min(
            spare[sku],
            key=lambda p: (
                tuple(p.position) != cell,  # already there: a staged worklist
                natural_side(p.position) != want,
                abs(p.position.x - cell[0]) + abs(p.position.y - cell[1]),
            ),
        )
        spare[sku].remove(best)
        where[best.id] = cell

    for cell, s in lay.slot_sku.items():
        give(cell, s)
    for cell, s in lay.lot_sku.items():
        give(cell, s)
    free = list(lay.dump)
    for ps in spare.values():
        for p in ps:
            if in_footprint(lay, tuple(p.position)):
                where[p.id] = free.pop(0)
    return where


def in_footprint(lay: Layout, cell: Cell) -> bool:
    if lay.footprint is None:
        return False
    west, east, low = lay.footprint
    return west <= cell[0] <= east and cell[1] <= low


def natural_side(position: Position) -> int:
    """+1 if a robot pulling this pallet out of its rack has it on its east side, -1 if west."""
    return 1 if position.x in RACK_WEST else -1


def staged(wl: Worklist, tuning: Tuning) -> Worklist:
    """The same orders with setup already done: every pallet that `targets` moves is where it
    is going, and the robots are on row 0. For bounds, and for work on anything but setup."""
    lay = lay_out(wl, tuning)
    where = targets(wl, lay)
    pallets = tuple(Pallet(p.id, Position(*where.get(p.id, p.position)), p.sku) for p in wl.pallets)
    robots = tuple(Robot(r.id, Position(*lay.pockets[r.id])) for r in wl.robots)
    return Worklist(robots, wl.sku_capacities, pallets, wl.orders)


class RingChain(Chain):
    """A chain that never lets go of a cell with a pallet just as someone else's pallet arrives.

    `Chain` stops a robot or pallet entering a cell that anything else leaves in the same
    timestep, but only for whoever plans second. A robot planning later can still drag its
    pallet out of a cell in the very timestep an earlier plan drags a pallet in. The written
    rules allow that and the referee accepts the moves, but its index of pallets by cell then
    forgets the pallet that arrived (it files the arrival, then erases the cell for the
    departure), and that pallet's next undock fails with "no pallet at undock target". Found
    by the referee on the first full ring run. The lanes never met it, so `Chain` is unchanged.
    """

    def _can_be_at(self, pos: Cell, state: int, came_from: Cell) -> bool:
        if not super()._can_be_at(pos, state, came_from):
            return False
        if pos != came_from and self.carry:
            staying = set(self._shape(pos))
            for cell in self._shape(came_from)[1:]:
                arriving = self.fleet.bookings.get((cell[0], cell[1], state), 0)
                if cell not in staying and arriving < 0 and arriving != ~self.robot:
                    return False
        return True


class Solver:
    def __init__(self, wl: Worklist, tuning: Tuning | None = None, lay: Layout | None = None) -> None:
        self.wl = wl
        self.tuning = tuning or Tuning()
        # The layout depends on the orders' demand and on where the pallets start, so a
        # caller that changes the orders, or stages the worklist, must pass the layout it
        # worked out from the real one.
        self.lay = lay or lay_out(wl, self.tuning)
        lay = self.lay
        self.fleet = Fleet(
            robot_cell=[tuple(r.position) for r in wl.robots],
            free_at=[0] * len(wl.robots),
            pallet_cell=[tuple(p.position) for p in wl.pallets],
        )
        self.sku = [p.sku for p in wl.pallets]
        self.cap = [wl.sku_capacities[p.sku] for p in wl.pallets]
        self.stock = list(self.cap)  # what is left after every committed pick
        self.target = targets(wl, lay)
        at = {cell: p for p, cell in self.target.items()}
        # Setup: the pallets not yet where they are going. Empty if the worklist was staged.
        self.jobs = [p for p, cell in self.target.items() if tuple(wl.pallets[p].position) != cell]
        self.hauled = 0
        # Two rings. Which way each pallet faces: +1 if a robot docking it stands to its west.
        # A pallet keeps this through setup, because it is only ever set down to be docked
        # again from the same side.
        self.nat = {p.id: natural_side(p.position) for p in wl.pallets}
        # Pallets standing where the rings will be: these are moved aside before anything else.
        self.to_clear = [
            p.id
            for p in wl.pallets
            if in_footprint(lay, tuple(p.position)) and self.target.get(p.id) != tuple(p.position)
        ]
        self.hold_free = {nat: list(cells) for nat, cells in lay.hold.items()}
        # Each corridor is filled from both ends at once: (corridor, end) -> the slots still to
        # fill on its west and east sides, in the order they have to go in.
        self.zip: dict[tuple[int, str], dict[int, list[Cell]]] = {}
        self.lane_free: dict[tuple[int, str], int] = {}
        self.pallet_for = {cell: p for p, cell in self.target.items()}
        if lay.footprint is not None:
            pending = {self.target[p] for p in self.jobs}
            middle = TOP + (lay.bottom - TOP) // 2
            for c in (*lay.down, *lay.up):
                for end in ("top", "bottom"):
                    sides = {}
                    for side in (-1, 1):
                        rows = [
                            cell
                            for cell in pending
                            if cell[0] == c + side and lay.ring_of.get(cell, -1) != -1
                            if (cell[1] <= middle) == (end == "top")
                        ]
                        sides[side] = sorted(rows, key=lambda cell: -cell[1] if end == "top" else cell[1])
                    self.zip[(c, end)] = sides
                    self.lane_free[(c, end)] = 0
        self.pairs = 0  # setup trips that carried two pallets
        self.setup_done_at = 0
        self.place: dict[int, Cell] = {}  # pallet -> the slot it stands in
        self.by_ring: list[dict[int, list[int]]] = []  # ring -> SKU -> pallets standing for it
        for ring in range(len(lay.reach)):
            mine: dict[int, list[int]] = {}
            for cell, s in lay.slot_sku.items():
                if lay.ring_of[cell] in (ring, -1):
                    assert self.sku[at[cell]] == s
                    mine.setdefault(s, []).append(at[cell])
                    self.place[at[cell]] = cell
            self.by_ring.append(mine)
        self.ready_at = [0] * len(wl.pallets)  # first timestep a standing pallet can be picked
        for p in self.jobs:
            self.ready_at[p] = INF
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
        # Enclosed SKUs (one ring): which side their column is dug out from, and their other
        # pallets, wherever those are.
        self.dig_side: dict[int, int] = {}
        if self.tuning.rings == 1:
            for cell, s in lay.slot_sku.items():
                if cell not in lay.open_side:
                    self.dig_side[s] = -1 if cell[0] == lay.down[0] + 1 else 1
        self.others = {
            s: [p.id for p in wl.pallets_by_sku[s] if p.id not in self.place] for s in self.dig_side
        }
        self.junk_free = list(lay.junk)
        self.spent: dict[int, Cell] = {}  # enclosed pallets already replaced once -> where they were left
        self.dug = 0
        self.left = Counter(wl.total_demand)  # demand not yet committed as picks
        self.rate = {s: n / 26000 for s, n in wl.total_demand.items()}  # units a timestep, roughly
        self.most = Counter()  # the most any one order needs of each SKU
        for o in wl.orders:
            for s, n in Counter(o.skus).items():
                self.most[s] = max(self.most[s], n)
        self.waiting = list(range(len(wl.orders)))
        if self.tuning.seed is not None:
            random.Random(self.tuning.seed).shuffle(self.waiting)
        self.items = [tuple(Counter(o.skus).items()) for o in wl.orders]
        self.size = [len(o.skus) for o in wl.orders]
        self.sleep = [0] * len(wl.robots)
        self.fulfilled = 0
        self.done_at = 0
        self.now = 0
        self._robot = 0  # the robot the job being planned is for (see `_job`)
        self._host: Chain | None = None
        self._snap: tuple | None = None
        self._pending = None
        self._touched: set[int] = set()
        self.mid_lap = 0  # refill jobs done in the middle of a lap
        self.exchanges = 0  # trips that brought a spare up and took a finished pallet down
        self.straight_back = 0  # of `taken`: refilled pallets pushed straight back into a slot
        self.brought = self.taken = self.direct = 0  # spares brought, empties refilled, refilled in place
        self.refilling = not self.tuning.endless
        self.refills_of = Counter()  # two rings: how often each pallet went to the bottom row
        # The clock and what the checkpoint search needs (fleet/checkpoint.py): kept here, not
        # in `solve`, so that a run can stop, be saved, be restored and carry on.
        self.idle_since = 0
        self.schedule = [(int(t), tuple(nudge)) for t, nudge in self.tuning.nudges]  # nudges still to come
        self.rank = 0  # the next choice (of order, corridor end or pallet to clear) is this far from the best
        self.no_job = 0  # this many laps carry no refill job
        self.orders_by_ring = [0] * len(self.by_ring)
        self.blocking: set[int] = set()  # two rings: pallets an unplannable order is short of
        self.there_and_back = 0  # two rings: pallets taken to the bottom row and straight back
        if not self.jobs:
            self._close_the_shelf()

    def _close_the_shelf(self) -> None:
        """Every haul is booked, so the walls are final: robots carrying nothing can share
        distance fields computed once (see `Chain._distances`)."""
        lay = self.lay
        cells = {c for group in (*lay.lots.values(), *lay.spare_slots.values()) for c in group}
        self.fleet.shelf = frozenset({*self.fleet.pallet_cell, *cells})

    # -- setup: as plain as it can be ---------------------------------------------
    #
    # One pallet a trip. Pull it out of its rack, let go and take hold again from the other
    # side if it has to be pushed from there, drive to where it is going, push it in. Nothing
    # here is tuned: it exists so that a whole run can be watched in the official testbench.

    def _allowed(self, p: int) -> bool:
        """An enclosed column fills from the top down, each pallet slid up the corridor from
        the bottom, so the one above must be in first."""
        cell = self.target[p]
        if cell not in self.lay.slot_sku or cell in self.lay.open_side or cell[1] == TOP:
            return True
        above = (cell[0], cell[1] - 1)
        return all(self.target[q] != above for q in self.jobs)

    def _turn(self, chain: Chain, p: int, start: Cell, nat: int, want: Cell) -> None:
        """The robot holds `p` on its `nat` side and needs it on its `want` side: take it to the
        open rows between the two blocks of racks, let go, walk round it, and take hold again."""
        turn_x = start[0] - 2 * nat
        if in_footprint(self.lay, (turn_x, TURN_ROW)):
            turn_x = self.lay.footprint[0] - 3  # the aisle west of the rings
        chain.walk_to((turn_x, TURN_ROW))
        chain.undock(p)
        out = (turn_x + nat, TURN_ROW)
        chain.walk_to((out[0] - want[0], out[1] - want[1]))
        chain.dock(p)

    def _clear(self, robot: int, now: int) -> bool:
        """Two rings: move a pallet off the ground the rings need, to wait three cells away.
        One that faces west waits on the floor west of ring A; one that faces east, in the
        gap. Each is set down held from the side it will be picked up from again."""
        here = self.fleet.robot_cell[robot]
        nearest = sorted(self.to_clear, key=lambda p: self._far(here, self.fleet.pallet_cell[p]))
        skip, self.rank = min(self.rank, max(0, len(nearest) - 1)), 0
        for p in nearest[skip : skip + 6]:
            start, nat = self.fleet.pallet_cell[p], self.nat[p]
            for hold in sorted(self.hold_free[nat], key=lambda cell: self._far(cell, start))[:3]:
                chain = RingChain(self.fleet, robot, now)
                try:
                    chain.walk_to((start[0] - nat, start[1]))
                    chain.dock(p)
                    chain.walk_to((hold[0] - nat, hold[1]))
                    chain.leave_here(p)
                    chain.commit()
                except NoPlan:
                    continue
                self.to_clear.remove(p)
                self.hold_free[nat].remove(hold)
                self.hauled += 1
                self.setup_done_at = max(self.setup_done_at, chain.t)
                return True
        return False

    @staticmethod
    def _far(a: Cell, b: Cell) -> int:
        return abs(a[0] - b[0]) + abs(a[1] - b[1])

    def _zip(self, robot: int, now: int) -> bool:
        """Two rings: fill the next slot on each side of a corridor in one trip. The robot
        carries one pallet on its west side and one on its east, drives in at one end of the
        corridor, sets down the deeper one and then the other. From the top a corridor fills
        from the middle upwards, from the bottom from the middle downwards, so both ends can
        be worked at once and a pallet never has to pass one already standing."""
        here = self.fleet.robot_cell[robot]
        lanes = [
            lane
            for lane, sides in self.zip.items()
            if (sides[-1] or sides[1]) and self.lane_free[lane] <= now
        ]
        lanes.sort(key=lambda lane: -len(self.zip[lane][-1]) - len(self.zip[lane][1]))
        skip, self.rank = min(self.rank, max(0, len(lanes) - 1)), 0
        for lane in lanes[skip : skip + 4]:
            c, end = lane
            items = [(self.zip[lane][side][0], side) for side in (-1, 1) if self.zip[lane][side]]
            for load in (items, *([[item] for item in items] if len(items) > 1 else [])):
                times = self._zip_trip(robot, now, here, c, end, load)
                if times is None:
                    continue
                for cell, side in load:
                    p = self.pallet_for[cell]
                    self.zip[lane][side].pop(0)
                    self.jobs.remove(p)
                    self.ready_at[p] = times[p]
                    self.hauled += 1
                self.pairs += len(load) == 2
                self.lane_free[lane] = max(times.values())
                self.setup_done_at = max(self.setup_done_at, self.fleet.free_at[robot])
                if not self.jobs:
                    self._close_the_shelf()
                return True
        return False

    def _zip_trip(self, robot: int, now: int, here: Cell, c: int, end: str, load: list) -> dict | None:
        turning = [item for item in load if self.nat[self.pallet_for[item[0]]] != item[1]]
        if len(turning) > 1:
            return None  # only a robot holding nothing else can turn a pallet round
        order = sorted(
            load,
            key=lambda item: (
                item not in turning,
                self._far(here, self.fleet.pallet_cell[self.pallet_for[item[0]]]),
            ),
        )
        chain = RingChain(self.fleet, robot, now)
        times = {}
        try:
            for cell, side in order:
                p = self.pallet_for[cell]
                start, nat = self.fleet.pallet_cell[p], self.nat[p]
                chain.walk_to((start[0] - nat, start[1]))
                chain.dock(p)
                if nat != side:
                    self._turn(chain, p, start, nat, (side, 0))
            chain.walk_to((c, 1 if end == "top" else self.lay.bottom))
            for cell, _ in sorted(load, key=lambda item: item[0][1], reverse=end == "top"):
                chain.walk_to((c, cell[1]))
                chain.leave_here(self.pallet_for[cell])
                times[self.pallet_for[cell]] = chain.t
            chain.commit()
        except NoPlan:
            return None
        return times

    def _haul(self, robot: int, now: int) -> bool:
        here = self.fleet.robot_cell[robot]
        if self.to_clear:
            if self._clear(robot, now):
                return True
        elif any(sides[-1] or sides[1] for sides in self.zip.values()):
            if self._zip(robot, now):
                return True
        else:
            todo = sorted(
                filter(self._allowed, self.jobs), key=lambda p: self._far(here, self.fleet.pallet_cell[p])
            )
            for p in todo[:6]:
                start = self.fleet.pallet_cell[p]
                cell = self.target[p]
                push = self.lay.push_from[cell]
                nat = self.nat[p]
                want = (cell[0] - push[0], cell[1] - push[1])
                chain = RingChain(self.fleet, robot, now)
                try:
                    chain.walk_to((start[0] - nat, start[1]))
                    chain.dock(p)
                    if want != (nat, 0):
                        self._turn(chain, p, start, nat, want)
                    chain.walk_to(push)
                    chain.leave_here(p)
                    chain.commit()
                except NoPlan:
                    continue
                self.hauled += 1
                self.setup_done_at = max(self.setup_done_at, chain.t)
                self.jobs.remove(p)
                self.ready_at[p] = chain.t
                if not self.jobs:
                    self._close_the_shelf()
                return True
        # Nothing to carry from here: get out of everyone's way.
        return here[1] != 0 and self._step_aside(robot, now, self.lay.pockets)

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
        for p in self.by_ring[ring].get(sku, ()):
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

        def along_the_lap(stop: tuple) -> int:
            (x, y), cell = stop[0], stop[1]
            if cell in self.lay.shared:  # on the row above: after ring A's lap, before ring B's
                return 1000 + x if ring == 0 else -1000 + x
            return y if x == down_x else 100 - y

        stops.sort(key=along_the_lap)
        return stops

    def _lap(self, robot: int, now: int, order: int, ring: int, job: bool = False) -> tuple | None:
        """One order planned start to finish, or None if it can't be planned now. With `job`,
        a refill job is fitted in at the bottom of the ring, between the way down and the way
        up, if there is one and it doesn't touch a pallet this lap still has to pick from.
        Returns (chain, stops, what to record for the job or None)."""
        stops = self._stops(order, ring)
        if stops is None:
            return None
        chain = RingChain(self.fleet, robot, now)
        pending = None
        try:
            for k, (stand, cell, n, p) in enumerate(stops):
                if job and stand[0] == self.lay.up[ring] and cell not in self.lay.shared:
                    job = False  # the first stop on the way up: the robot is at the bottom now
                    if self._job(robot, now, host=chain):
                        if self._touched & {q for _, _, _, q in stops[k:]}:
                            chain.restore(self._snap)
                        else:
                            pending = self._pending
                chain.walk_to(stand, stay=n)
                if chain.t < self.ready_at[p]:
                    if len(self.by_ring) > 1 and self.ready_at[p] - chain.t > 5:
                        return None  # it is away at the bottom row: the other ring has one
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
        return chain, stops, pending

    def _pick(self, robot: int, now: int) -> bool:
        found = []
        for order in self.waiting[: self.tuning.look]:
            for ring in range(len(self.lay.reach)):
                planned = self._lap(robot, now, order, ring)
                if planned is not None:
                    cost = planned[0].t - self.size[order]  # everything but the picks themselves
                    found.append((cost, len(found), order, ring, planned))  # ties: the first found
        best = None
        if found:
            found.sort(key=lambda entry: entry[:2])
            cost, _, order, ring, planned = found[min(self.rank, len(found) - 1)]
            self.rank = 0
            best = (cost, *planned, order, ring)
        if best is None:
            # No order can be planned. If that is for want of stock, go and see to it.
            if self.refilling and len(self.by_ring) > 1:
                for order in self.waiting[: self.tuning.look]:
                    for ring in self.by_ring:
                        for s, n in self.items[order]:
                            self.blocking.update(p for p in ring.get(s, ()) if self.stock[p] < n)
            if self.refilling and self._job(robot, now):
                return True
            # Left somewhere in the ring by setup, with nothing it can plan: go and rest on row 0.
            return self.fleet.robot_cell[robot][1] != 0 and self._step_aside(robot, now, self.lay.pockets)
        _, chain, stops, pending, order, ring = best
        if self.no_job:
            self.no_job -= 1
        elif self.refilling:
            with_job = self._lap(robot, now, order, ring, job=True)
            if with_job is not None and with_job[2] is not None:
                chain, stops, pending = with_job
        picked_at = {cell: t for t, kind, cell in chain.acts if kind == "pick"}  # the last pick of each
        try:
            chain.commit()
        except NoPlan:
            return False
        self.waiting.remove(order)
        for _, cell, n, p in stops:
            self.stock[p] -= n
            self.left[self.sku[p]] -= n
            self.last_pick[p] = max(self.last_pick[p], picked_at[cell])
        if pending is not None:
            pending()
            self.mid_lap += 1
        for _, _, _, p in stops:
            if p in self.place:
                self._maybe_retire(ring, p)
        self.fulfilled += 1
        self.orders_by_ring[ring] += 1
        self.done_at = max(self.done_at, chain.t)
        return True

    def _maybe_retire(self, ring: int, p: int) -> None:
        """Stop picking from a nearly empty pallet once a fuller one of its SKU stands."""
        others = [q for q in self.by_ring[ring][self.sku[p]] if q != p and q not in self.retiring]
        dregs = self.tuning.dregs
        if self.sku[p] in self.lay.doubles:  # a full one is always standing: don't wait for the last few
            dregs = max(dregs, self.most[self.sku[p]] // 3)
        if others and self.stock[p] < dregs and self.left[self.sku[p]] > 0:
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
            if s in self.endless_skus or s in self.dig_side or s in self.lay.doubles or not parked:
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
            chain = self._job_chain(now)
            try:
                chain.walk_to((lot_cell[0] + side, lot_cell[1]))
                chain.dock(p)
                chain.walk_to(self._beside(slot))
                chain.leave_here(p)
            except NoPlan:
                self._undo(chain)
                continue
            # Don't go back down empty-handed: take away a pallet that is finished with on
            # this side, the nearest to where the robot now stands, on the same trip.
            arrived = chain.t
            snap = chain.snapshot()
            also = None
            waiting = [q for q in self.retiring if self.side[q] == side]
            for q in sorted(waiting, key=lambda q: abs(self.place[q][1] - slot[1])):
                try:
                    also = (q, *self._take_steps(chain, q, vacated=lot_cell, used=slot), chain.t)
                    break
                except NoPlan:
                    chain.restore(snap)

            def done(s=s, p=p, side=side, slot=slot, lot_cell=lot_cell, arrived=arrived, also=also) -> None:
                self.parked[s].remove(p)
                self.lot_free[side].append(lot_cell)
                self.lot_free[side].sort(key=self.lay.lots[side].index)
                self.slot_free[side].remove(slot)
                self.place[p] = slot
                self.ready_at[p] = arrived
                self.by_ring[0][s].append(p)
                for q in self.by_ring[0][s]:
                    self._maybe_retire(0, q)
                self.brought += 1
                if also:
                    self._took(*also)
                    self.exchanges += 1

            if self._finish(chain, done, {also[0]} if also else set()):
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
            and s not in self.lay.doubles
            and p not in self.retiring
            and any(q != p and q not in self.retiring for q in standing)
        ]
        if doubled and not any(self.side[p] == side for p in self.retiring):
            self.retiring.add(min(doubled, key=lambda p: self.stock[p]))

    def _take_steps(
        self, chain: Chain, p: int, vacated: Cell | None = None, used: Cell | None = None
    ) -> tuple[Cell, bool]:
        """Add to `chain`: pull out a pallet nobody picks from any more and refill it on the
        bottom row. A doubled SKU's pallet goes back to its own slot. Otherwise, if its SKU is
        due another pallet by then, it goes into the lowest empty slot; if not, it is parked
        as a spare (in `vacated`, the lot cell this trip has just emptied, if there is one).
        Returns where it went and whether that was a slot. NoPlan if it can't be done."""
        side, slot, s = self.side[p], self.place[p], self.sku[p]
        have = self._have(s)
        home = s in self.lay.doubles
        back = home or (have < self.tuning.due * self._low(s) and self.left[s] > have)
        if home:
            goal = slot
        elif back:
            goal = max([slot, *(c for c in self.slot_free[side] if c != used)], key=lambda c: c[1])
        elif vacated or self.lot_free[side]:
            goal = vacated or self.lot_free[side][0]
        else:
            raise NoPlan("nowhere to park it")
        chain.walk_to(self._beside(slot))
        chain.wait_until(self.last_pick[p] + 1)
        chain.dock(p)
        chain.walk_to((slot[0] + 2 * side, 39))
        chain.walk_to(self.lay.push_from[goal])
        chain.leave_here(p)
        return goal, back

    def _took(self, p: int, goal: Cell, back: bool, at: int) -> None:
        side, slot, s = self.side[p], self.place[p], self.sku[p]
        self.retiring.remove(p)
        self.stock[p] = self.cap[p]
        self.slot_free[side].append(slot)
        self.taken += 1
        if back:
            self.slot_free[side].remove(goal)
            self.place[p] = goal
            self.ready_at[p] = at
            self.straight_back += 1
        else:
            self.by_ring[0][s].remove(p)
            del self.place[p]
            self.lot_free[side].remove(goal)
            self.parked[s].append(p)

    def _take(self, now: int) -> bool:
        """A trip only to take a finished pallet away: when no spare is wanted anywhere."""
        for p in sorted(self.retiring, key=lambda p: self.last_pick[p]):
            # A finished pallet that isn't in anyone's way can wait for the trip that next
            # brings a spare to its side, and go down on that. One that holds the side's last
            # empty slot, or a doubled SKU's (its own slot is waiting for it), goes now.
            side = self.side[p]
            waiting = sum(1 for q in self.retiring if self.side[q] == side)
            if (
                self.sku[p] not in self.lay.doubles
                and self.slot_free[side]
                and waiting <= self.tuning.patience
            ):
                continue
            chain = self._job_chain(now)
            try:
                goal, back = self._take_steps(chain, p)
            except NoPlan:
                self._undo(chain)
                continue
            at = chain.t
            if self._finish(
                chain, lambda p=p, goal=goal, back=back, at=at: self._took(p, goal, back, at), {p}
            ):
                return True
        return False

    def _refill_in_place(self, now: int) -> bool:
        """A SKU with no spare: take its one pallet to the bottom row and straight back.
        While it is away no order that needs it can pass, so this is left as late as it can be."""
        for s, standing in self.by_ring[0].items():
            if s in self.endless_skus or s in self.dig_side or self.parked[s] or len(standing) != 1:
                continue
            p = standing[0]
            if p not in self.side or self.stock[p] >= self.most[s] or self.left[s] <= self.stock[p]:
                continue
            slot, side = self.place[p], self.side[p]
            chain = self._job_chain(now)
            try:
                chain.walk_to(self._beside(slot))
                chain.wait_until(self.last_pick[p] + 1)
                chain.dock(p)
                chain.walk_to((slot[0] + 2 * side, 39))
                chain.walk_to(self._beside(slot))
                chain.leave_here(p)
            except NoPlan:
                self._undo(chain)
                continue
            at = chain.t

            def done(p=p, at=at) -> None:
                self.stock[p] = self.cap[p]
                self.ready_at[p] = at
                self.direct += 1

            if self._finish(chain, done, {p}):
                return True
        return False

    def _from_rack(self, chain: Chain, p: int, want: Cell) -> None:
        """Dock a pallet that is still in its rack so that it ends up on the `want` side of the
        robot, turning it round in the open rows if the rack offers it from the other side."""
        start = self.fleet.pallet_cell[p]
        nat = natural_side(Position(*start))
        chain.walk_to((start[0] - nat, start[1]))
        chain.dock(p)
        if want != (nat, 0):
            chain.walk_to((start[0] - 2 * nat, TURN_ROW))
            chain.undock(p)
            out = (start[0] - nat, TURN_ROW)
            chain.walk_to((out[0] - want[0], out[1] - want[1]))
            chain.dock(p)

    def _into_rack(self, chain: Chain, p: int, cell: Cell, held: Cell) -> None:
        """Push a pallet the robot holds on its `held` side into an empty rack cell, turning
        it round in the open rows first if the rack is entered from the other side."""
        nat = natural_side(Position(*cell))
        if held != (nat, 0):
            chain.walk_to((cell[0] - 2 * nat, TURN_ROW))
            out = (chain.pos[0] + held[0], chain.pos[1] + held[1])
            chain.undock(p)
            chain.walk_to((out[0] - nat, out[1]))
            chain.dock(p)
        chain.walk_to((cell[0] - nat, cell[1]))
        chain.leave_here(p)

    def _dig(self, now: int) -> bool:
        """Replace a pallet in an enclosed column, through the outer slot in the same row.

        Seen from the west side, with the runner's floor in columns `far` and `near`:

            far near | outer corridor inner
             R   .   |   Q      .       O        N: the new pallet, O: the old one,
                                                 Q: whatever stands in the outer slot

        N is brought and set down one row to one side. Q is pulled out and set down two rows
        to the other side. The runner walks through Q's slot into the corridor, pulls O out
        across it and sets it down one row from Q. N goes in, O is moved over to where N
        waited, Q goes back, and O is taken to a lot. While this runs nobody can pick Q's SKU,
        and the corridor cell is the runner's twice, for a few timesteps each.
        """
        f = self.fleet
        occupant = {cell: p for p, cell in self.place.items()}
        due = []
        for s, side in self.dig_side.items():
            old = self.by_ring[0][s][0]
            have = self.stock[old]
            if s in self.endless_skus or have >= self._low(s) or self.left[s] <= have:
                continue
            if self.others[s]:
                due.append((have / self.rate[s], s, side, old))
        for _, s, side, old in sorted(due):
            # The new pallet: a full one from the lot if there is one, else one still in its
            # rack, else one replaced earlier, which goes by the bottom row on its way. The
            # old pallet has to be left somewhere: in the new one's lot cell if it had one.
            new = goal = staged_at = None
            used = False
            for p in sorted(self.others[s], key=lambda p: (p not in self.parked[s], p in self.spent)):
                used = p in self.spent
                staged_at = f.pallet_cell[p] if (p in self.parked[s] or used) else None
                if staged_at:
                    goal = staged_at
                elif side == -1 and self.junk_free:
                    goal = self.junk_free[0]
                elif len(self.lot_free[side]) > 1:
                    goal = self.lot_free[side][-1]
                else:
                    goal = f.pallet_cell[p]  # nowhere nearer: the rack cell the new one leaves
                if goal is not None:
                    new = p
                    break
            if new is None:
                continue
            inner = self.place[old]
            y = inner[1]
            xs = inner[0] + 2 * side
            near, far, corridor = xs + side, xs + 2 * side, xs - side
            d = 1 if y > TOP + 2 else -1
            q = occupant.get((xs, y))
            if q is not None and (self.ready_at[q] > now or q in self.retiring):
                continue  # the outer pallet is itself away, or about to be
            chain = self._job_chain(now)
            q_back = 0
            try:
                if staged_at:
                    chain.walk_to(self.lay.push_from[staged_at])
                    chain.dock(new)
                else:
                    self._from_rack(chain, new, (-side, 0))
                if used:
                    chain.walk_to((far, 39))
                chain.walk_to((far, y + d))
                chain.undock(new)
                if q is not None:
                    chain.walk_to((near, y))
                    chain.wait_until(self.last_pick[q] + 1)
                    chain.dock(q)
                    chain.walk_to((far, y - 2 * d))
                    chain.undock(q)
                chain.walk_to((corridor, y))
                chain.wait_until(self.last_pick[old] + 1)
                chain.dock(old)
                chain.walk_to((far, y - d))
                chain.undock(old)
                chain.walk_to((far, y + d))
                chain.dock(new)
                chain.walk_to((corridor, y))
                chain.leave_here(new)
                new_in = chain.t
                chain.walk_to((far, y - d))
                chain.dock(old)
                chain.walk_to((far, y + d))
                chain.undock(old)
                if q is not None:
                    chain.walk_to((far, y - 2 * d))
                    chain.dock(q)
                    chain.walk_to((near, y))
                    chain.leave_here(q)
                    q_back = chain.t
                chain.walk_to((far, y + d))
                chain.dock(old)
                if goal in self.lay.push_from:
                    chain.walk_to(self.lay.push_from[goal])
                    chain.leave_here(old)
                else:
                    self._into_rack(chain, old, goal, (-side, 0))
            except NoPlan:
                self._undo(chain)
                continue

            def done(
                s=s,
                side=side,
                old=old,
                new=new,
                goal=goal,
                used=used,
                inner=inner,
                q=q,
                new_in=new_in,
                q_back=q_back,
            ) -> None:
                self.others[s].remove(new)
                self.others[s].append(old)
                self.spent[old] = goal
                if self.spent.pop(new, None):
                    self.stock[new] = self.cap[new]
                self.by_ring[0][s] = [new]
                del self.place[old]
                self.place[new] = inner
                self.ready_at[new] = new_in
                if q is not None:
                    self.ready_at[q] = q_back
                if new in self.parked[s]:
                    self.parked[s].remove(new)
                elif used:
                    pass  # the old pallet takes the cell the used one waited in
                elif goal in self.junk_free:
                    self.junk_free.remove(goal)
                elif goal in self.lot_free[side]:
                    self.lot_free[side].remove(goal)
                self.dug += 1

            if self._finish(chain, done, {old, new} | ({q} if q is not None else set())):
                return True
        return False

    def _rescue(self) -> None:
        """A SKU with no spare parked and two nearly empty pallets standing, neither empty
        enough to be given up on: give up on the emptier, so that it is refilled."""
        for s, standing in self.by_ring[0].items():
            live = [p for p in standing if p not in self.retiring]
            if s in self.dig_side or s in self.endless_skus or self.parked[s] or len(live) < 2:
                continue
            have = sum(self.stock[p] for p in live)
            if have < self.most[s] and self.left[s] > have:
                self.retiring.add(min(live, key=lambda p: self.stock[p]))

    # A refill job is planned either on a chain of its own or in the middle of a lap, when the
    # robot is at the bottom of the ring anyway. The four job methods above don't know which:
    # they ask `_job_chain` for the chain, and hand `_finish` what to record once it is booked.

    def _job_chain(self, now: int) -> Chain:
        return self._host if self._host is not None else RingChain(self.fleet, self._robot, now)

    def _undo(self, chain: Chain) -> None:
        if chain is self._host:
            chain.restore(self._snap)

    def _finish(self, chain: Chain, done, touched: set[int]) -> bool:
        if chain is self._host:
            self._pending, self._touched = done, touched
            return True
        try:
            chain.commit()
        except NoPlan:
            return False
        done()
        return True

    def _job(self, robot: int, now: int, host: Chain | None = None) -> bool:
        """Plan one refill job for this robot, the most pressing there is. With `host`, its
        steps are added to that chain and `self._pending` is what to record after the commit."""
        self._robot, self._host, self._pending, self._touched = robot, host, None, set()
        self._snap = host.snapshot() if host is not None else None
        if len(self.by_ring) > 1:
            ok = self._there_and_back(now)
        else:
            self._rescue()
            ok = self._bring(now) or self._take(now) or self._dig(now) or self._refill_in_place(now)
        self._host = None
        return ok

    def _there_and_back(self, now: int) -> bool:
        """Two rings: take a low pallet to the bottom row and bring it straight back, while
        the other ring's stands in for it. Only if the SKU's standing pallets together can't
        cover what is still to come: a pallet that is merely the emptier of two is left alone.

        A pallet in an outer column is pulled out sideways. One in an enclosed column comes
        out through the outer slot in its row, as in `_dig`: the outer pallet is set down two
        rows up the floor, and put back afterwards."""
        due = []
        for r, ring in enumerate(self.by_ring):
            for s, standing in ring.items():
                total = sum(self.stock[q] for q in {q for other in self.by_ring for q in other.get(s, ())})
                for p in standing:
                    # Ring A is the only one with the single-pallet SKUs, so every order that
                    # needs one of those is picked there whatever the other ring holds: its
                    # pallets are judged on their own, against about half of what is to come.
                    short = self.left[s] > total or (r == 0 and self.left[s] / 2 > self.stock[p])
                    wanted = p in self.blocking or (short and self.stock[p] < self._low(s))
                    if wanted and self.ready_at[p] <= now:
                        due.append((p not in self.blocking, self.stock[p] / self.rate[s], p))
        occupant = {cell: p for p, cell in self.place.items()}
        for *_, p in sorted(set(due))[:4]:
            slot = self.place[p]
            y = slot[1]
            chain = self._job_chain(now)
            q = None
            q_back = 0
            try:
                if slot in self.lay.shared:
                    below = self.lay.push_from[slot]
                    middle = self.lay.down[0] + 6
                    chain.walk_to(below)
                    chain.wait_until(self.last_pick[p] + 1)
                    chain.dock(p)
                    chain.walk_to((middle if slot[1] == 0 else slot[0], 39))
                    chain.walk_to(below)
                    chain.leave_here(p)
                    at = chain.t
                elif slot in self.lay.open_side:
                    side = self.lay.open_side[slot]
                    chain.walk_to(self._beside(slot))
                    chain.wait_until(self.last_pick[p] + 1)
                    chain.dock(p)
                    chain.walk_to((slot[0] + 2 * side, 39))
                    chain.walk_to(self._beside(slot))
                    chain.leave_here(p)
                    at = chain.t
                else:
                    corridor = self.lay.stand[slot][0]
                    side = corridor - slot[0]  # from the pallet towards the corridor and the outer column
                    xs = slot[0] + 2 * side
                    near, far = xs + side, xs + 2 * side
                    q = occupant.get((xs, y))
                    if q is not None and self.ready_at[q] > now:
                        raise NoPlan("the outer pallet is itself away, or about to be")
                    aside = max(1, y - 2)  # never row 0: robots rest there
                    if (near, aside) in self.lay.slot_sku:
                        aside = y - 1  # a single stands at the top of the gap
                    # (One row can't be done at all: the third from the top beside the gap,
                    # where there is nowhere to set the outer pallet down. The layout puts
                    # each column's calmest SKUs at the top, so it has not been needed.)
                    if q is not None:
                        chain.walk_to((near, y))
                        chain.wait_until(self.last_pick[q] + 1)
                        chain.dock(q)
                        chain.walk_to((far, aside))
                        chain.undock(q)
                    chain.walk_to((corridor, y))
                    chain.wait_until(self.last_pick[p] + 1)
                    chain.dock(p)
                    chain.walk_to((far, 39))
                    chain.walk_to((corridor, y))
                    chain.leave_here(p)
                    at = chain.t
                    if q is not None:
                        chain.walk_to((far, aside))
                        chain.dock(q)
                        chain.walk_to((near, y))
                        chain.leave_here(q)
                        q_back = chain.t
            except NoPlan:
                self._undo(chain)
                continue

            def done(p=p, at=at, q=q, q_back=q_back) -> None:
                self.stock[p] = self.cap[p]
                self.ready_at[p] = at
                self.blocking.discard(p)
                self.refills_of[p] += 1
                if q is not None:
                    self.ready_at[q] = q_back
                    self.dug += 1
                self.there_and_back += 1

            if self._finish(chain, done, {p} | ({q} if q is not None else set())):
                return True
        return False

    def _step_aside(self, robot: int, now: int, goals: list[Cell]) -> bool:
        chain = RingChain(self.fleet, robot, now)
        try:
            chain.walk(goals, forever=True)
            chain.commit()
        except NoPlan:
            return False
        return True

    # -- the clock -------------------------------------------------------------

    def solve(self, give_up_at: int = 10**9, until: int | None = None) -> Fleet:
        """Run to the end. Raises RuntimeError if stuck, or if still going at `give_up_at`.

        With `until`, stop as soon as the clock reaches that timestep, before anything is
        planned at it. Calling `solve` again carries on exactly as if it had not stopped."""
        f = self.fleet
        robots = range(len(self.wl.robots))
        now = self.now
        while not self.finished():
            self.now = now
            while self.schedule and self.schedule[0][0] <= now:
                self.apply(self.schedule.pop(0)[1])
            if until is not None and now >= until:
                return f
            for r in robots:
                if f.free_at[r] > now or self.sleep[r] > now:
                    continue
                acted = self._haul(r, now) if self.jobs else self._pick(r, now)
                if acted:
                    self.idle_since = now
                else:
                    self.sleep[r] = now + self.tuning.nap
                if self.finished():
                    break
            if now - self.idle_since > 600 and all(f.free_at[r] <= now for r in robots):
                raise RuntimeError(f"stuck at timestep {now}: {self.fulfilled} orders done")
            if now > give_up_at:
                raise RuntimeError(f"still running at timestep {now}: {self.fulfilled} orders done")
            now = max(now + 1, min(max(f.free_at[r], self.sleep[r]) for r in robots))
        self.now = now
        f.cutoff = self.score()
        return f

    # -- the checkpoint search's contract (fleet/checkpoint.py) ---------------------------

    # Never changed after `__init__`, so shared between a solver and its snapshots.
    FIXED = (
        *("wl", "tuning", "fleet", "lay", "target", "items", "size", "sku", "cap", "most", "rate", "nat"),
        "pallet_for",
    )

    def finished(self) -> bool:
        if self.tuning.setup_only:
            return not self.jobs
        return not self.waiting

    def score(self) -> int:
        return self.setup_done_at if self.tuning.setup_only else self.done_at

    def solution_text(self) -> str:
        return self.fleet.solution_text()

    def advance(self, until: int | None = None, give_up_at: int = 10**9) -> bool:
        """Run on to timestep `until` (None: to the end). False if the run got stuck or ran too long."""
        try:
            self.solve(give_up_at=give_up_at, until=until)
        except RuntimeError:
            return False
        return True

    def snapshot(self) -> tuple[dict, dict]:
        state = {k: v for k, v in self.__dict__.items() if k not in self.FIXED}
        return copy.deepcopy(state), self.fleet.snapshot(self.now)

    def restore(self, snapshot: tuple[dict, dict]) -> None:
        state, fleet = snapshot
        self.__dict__.update(copy.deepcopy(state))
        self.fleet.restore(fleet)

    def nudge(self, rng: random.Random) -> tuple:
        """Make one decision differently from here on, chosen at random. Returns it, for `apply`."""
        kind = rng.choice(["nap", "nap", "rank", "rank", "no_job"])
        if kind == "nap":
            choice = ("nap", rng.randrange(len(self.wl.robots)), rng.choice([1, 2, 3, 5, 8, 13]))
        elif kind == "rank":
            choice = ("rank", rng.choice([1, 1, 2, 3]))
        else:
            choice = ("no_job", rng.choice([1, 2, 5]))
        self.apply(choice)
        return choice

    def apply(self, nudge: tuple) -> None:
        """One decision made differently:

        - ("nap", robot, n): that robot does nothing for n timesteps once it is next free;
        - ("rank", k): the next choice made is the (k+1)-th best and not the best. In setup
          that is which pallet is cleared or which end of which corridor is filled next;
          afterwards, which order (and ring) a free robot takes;
        - ("no_job", n): the next n laps carry no refill job.
        """
        kind, *numbers = nudge
        if kind == "nap":
            robot, n = numbers
            self.sleep[robot] = max(self.now, self.fleet.free_at[robot], self.sleep[robot]) + n
        elif kind == "rank":
            self.rank = int(numbers[0])
        elif kind == "no_job":
            self.no_job = int(numbers[0])
        else:
            raise ValueError(f"unknown nudge {nudge!r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fleet.rings", description=__doc__.split("\n")[0])
    ap.add_argument("--worklist", type=Path, default=Path("worklists/BIG_ORDER.txt"))
    ap.add_argument("--out", type=Path, default=Path("solutions"))
    ap.add_argument("--rings", type=int, choices=(1, 2), default=1)
    ap.add_argument("--look", type=int, default=4)
    ap.add_argument("--endless", action="store_true", help="pallets never run out (a bound)")
    ap.add_argument("--staged", action="store_true", help="start with setup already done")
    ap.add_argument("--seed", type=int, help="shuffle the order the orders are offered in")
    ap.add_argument("--gap", type=int, choices=(2, 3), default=2, help="two rings: cells between them")
    ap.add_argument(
        "--honest",
        action="store_true",
        help="if the solver gets stuck, write the run as far as it got instead of failing",
    )
    args = ap.parse_args(argv)
    tuning = Tuning(rings=args.rings, look=args.look, endless=args.endless, seed=args.seed, gap=args.gap)
    wl = load_worklist(args.worklist)
    lay = lay_out(wl, tuning)  # from the real worklist: it depends on where the pallets start
    if args.staged:
        wl = staged(wl, tuning)
    solver = Solver(wl, tuning, lay)
    stopped = ""
    try:
        solver.solve()
    except RuntimeError as stuck:
        if not args.honest:
            raise
        stopped = f" STOPPED EARLY ({stuck}): {solver.fulfilled} of {len(wl.orders)} orders"
        solver.fleet.cutoff = solver.done_at
    args.out.mkdir(parents=True, exist_ok=True)
    seeded = "" if args.seed is None else f"_seed{args.seed}"
    if args.rings == 2:
        seeded = f"_gap{args.gap}{seeded}"
    name = f"rings-{args.rings}{seeded}" + "".join(
        f"_{flag}" for flag in ("endless", "staged", "honest") if getattr(args, flag)
    )
    told = solver.referee_worklist()
    if told != load_worklist(args.worklist):
        (args.out / f"{name}_worklist.txt").write_text(dump_worklist(told))
        print(f"NOT the real worklist: score it against {args.out}/{name}_worklist.txt")
    (args.out / f"{name}_{solver.done_at}.txt").write_text(solver.fleet.solution_text())
    done = solver.fleet.done_actions()
    moves = sum(1 for a in done if a[2] == "move")
    orders = max(1, solver.fulfilled)
    if solver.hauled:
        print(
            f"setup: {solver.hauled} pallets hauled by timestep {solver.setup_done_at}"
            + (f", {solver.pairs} trips carried two" if solver.pairs else "")
        )
    if solver.refilling and args.rings == 2:
        print(
            f"pallets taken to the bottom row and back: {solver.there_and_back}, "
            f"{solver.dug} of them from enclosed columns; {solver.mid_lap} jobs done mid-lap; "
            f"orders picked in each ring: {solver.orders_by_ring}"
        )
    elif solver.refilling:
        print(
            f"spares brought {solver.brought}, empties refilled {solver.taken} "
            f"({solver.exchanges} on the trip that brought a spare), {solver.mid_lap} jobs done mid-lap, "
            f"{solver.straight_back} straight back in, refilled in place "
            f"{solver.direct}, enclosed pallets replaced {solver.dug}"
            + ("; ENCLOSED PALLETS ENDLESS" if solver.tuning.inner_endless else "")
        )
    print(
        f"{solver.done_at} timesteps{stopped}; per order: {moves / orders:.1f} moves, "
        f"{(solver.done_at * len(wl.robots) - len(done)) / orders:.1f} idle; "
        f"{solver.fleet.searches} path searches -> {args.out}/{name}_{solver.done_at}.txt"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
