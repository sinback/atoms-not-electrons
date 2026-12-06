"""Rings: every robot walks the same loop, one lap per order.

    PYTHONPATH=src python3 -m fleet.rings [--seed N] [--gap 2|3] [--out DIR]

A ring is two one-cell corridors three cells apart: down the west one, across the bottom,
up the east one, and fulfill on row 0. Each corridor sees a column of 25 pallets on either
side, so one lap passes four columns. Traffic is one-way, so nobody owns anything and all
five robots pick.

    x offset  -1 0 1 2 3 4          one ring of the two
    row 0        f   f              f: dead-end cells to fulfill and rest in
    row 1      . . . . . .
    rows 2-26  O v i i ^ O          O: open floor behind it. i: enclosed, back to back
    row 27       . . . .

Two whole rings stand side by side, two cells apart (`Tuning.gap`), so that every outer
column has open floor beside it. Ring A stands every SKU; ring B every SKU that has a second
pallet. Nothing is spare: a low pallet is taken to the bottom row and brought straight back
while the other ring's stands in for it (`Solver._there_and_back`). 200 pallets stand.

- Setup: the rings stand where the last rack is, so setup first moves that rack's pallets
  aside (`Solver._clear`), then fills every corridor from both ends, two pallets a trip
  (`Solver._zip`). Four single-pallet SKUs stand at the top of the gap between the rings.
  `staged` skips setup: the same worklist with every hauled pallet already in place.
- All five robots pick. Refilling is done by whichever robot is at the bottom of its lap:
  it leaves the ring there, does one job, and carries on up (`Solver._job`).
- A pallet in an enclosed column is refilled through the outer slot in its row.

The solver was first built for one ring, with spares waiting in lots beside it. That
version, and the experiments around it, stay on the feat/rings branch; STORYTELLING,
milestone 7, tells the story. docs/analysis/04-comb-bound.md says how the layout was chosen.
"""

from __future__ import annotations

import argparse
import copy
import random
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fleet.bookings import INF, WIDTH, Cell, Chain, Fleet, NoPlan
from warehouse import dump_worklist, load_worklist
from warehouse.model import Pallet, Position, Robot, Worklist

TOP = 2  # y of the first pallet in each column; rows above are free
ROWS = 25
TURN_ROW = 20  # rows 17 to 22 have no racks: room to let go of a pallet and walk round it
RACK_WEST = (10, 17, 24, 31, 38, 45)  # rack columns reached from their west; the others, from their east


@dataclass(frozen=True)
class Tuning:
    """Every number that was chosen rather than derived."""

    # Always 2. Kept so that the plans recorded in STORYTELLING and SUBMISSIONS, written as
    # Tuning(rings=2, ...), still build. The one-ring layout stays on feat/rings.
    rings: int = 2
    x0: int | None = None  # x of the first ring's west corridor
    look: int = 4  # waiting orders a free robot chooses among
    endless: bool = False  # pallets never run out: for bounds only
    nap: int = 2  # timesteps a robot that couldn't plan waits before trying again
    # How many cells of floor between them. Two is better than three by 244 (standard
    # error 31) on 24 paired seeds, and by as much again after the checkpoint search.
    gap: int = 2
    rows: int = ROWS  # slots in each column. 25 is the fewest that hold every SKU.
    singles_at_gap: bool = True  # four single-pallet SKUs stand where both rings pass
    setup_only: bool = False  # stop when setup is done; the score is then when the last haul ends
    nudges: tuple = ()  # (timestep, nudge) pairs from the checkpoint search: see `Solver.apply`
    seed: int | None = None  # shuffles the order the orders are offered in: for comparing settings fairly
    lead: int = 150  # a pallet is low below about this many timesteps' stock, plus one order's worth
    dregs: int = 2  # a pallet holding fewer than this, with a fuller one standing, is taken away

    def __post_init__(self) -> None:
        if self.rings != 2:
            raise ValueError("only two rings are on main; the one-ring layout stays on feat/rings")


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
    stand: dict[Cell, Cell] = field(default_factory=dict)  # slot -> where a robot stands to pick it
    # slot or lot cell -> where a robot stands to put a pallet in
    push_from: dict[Cell, Cell] = field(default_factory=dict)
    bottom: int = TOP + ROWS  # the row robots cross under the columns
    ring_of: dict[Cell, int] = field(default_factory=dict)  # slot -> which ring it belongs to (-1: both)
    shared: dict[Cell, int] = field(default_factory=dict)  # slots at the top of the gap
    footprint: tuple[int, int, int] | None = None  # (west x, east x, lowest row) the rings need clear
    hold: dict[int, list[Cell]] = field(default_factory=dict)  # where cleared pallets wait, by facing
    dump: list[Cell] = field(default_factory=list)  # where pallets in the way and not wanted are put


def lay_out(wl: Worklist, tuning: Tuning) -> Layout:
    """A first guess at placement: the SKUs that run out most stand where they are easiest
    to reach, in the outer columns and lowest, nearest the replenishment row."""
    n = wl.num_skus
    load = {s: wl.total_demand[s] / wl.sku_capacities[s] for s in range(n)}
    copies = {s: len(wl.pallets_by_sku[s]) for s in range(n)}
    out = Layout()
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
    # A single-pallet SKU that runs out has no other pallet to stand in for it, so it is best
    # in an outer column, where it can be pulled straight out. Trade places with the calmest
    # outer SKUs.
    for s in [s for s in ring_a[n_outer:] if copies[s] == 1 and load[s] > 1]:
        calm = max(k for k in range(n_outer) if copies[ring_a[k]] > 1)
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
    return out


def targets(wl: Worklist, lay: Layout) -> dict[int, Cell]:
    """Where setup takes each pallet: one of the right SKU to every slot, and the pallets
    standing where the rings go, and wanted by no slot, to the dump. A pallet with no entry
    stays in its rack. Where there is a choice, a pallet is preferred that the robot can pull
    out of its rack already holding it on the side it must push from (no letting go and
    re-docking), then the nearest."""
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


# The solver's state, grouped by what it is for. `Solver` owns one of each; every decision
# it makes is a method of `Solver` that reads and writes these.


@dataclass
class Facts:
    """Facts about the run fixed before it starts. Nothing changes them afterwards, so
    `Solver.snapshot` shares them instead of copying them (see `Solver.FIXED`)."""

    target: dict[int, Cell]  # pallet -> where it is going (its slot, or where it already is)
    pallet_for: dict[Cell, int]  # the inverse: cell -> the pallet going there
    # Which way each pallet faces: +1 if a robot docking it stands to its west. A pallet keeps
    # this through setup, because it is only ever set down to be docked again from the same side.
    nat: dict[int, int]
    sku: list[int]  # pallet -> its SKU
    cap: list[int]  # pallet -> its capacity
    items: list[tuple[tuple[int, int], ...]]  # order -> its (SKU, quantity) pairs
    size: list[int]  # order -> how many units it has
    most: Counter[int]  # the most any one order needs of each SKU
    rate: dict[int, float]  # SKU -> units a timestep, roughly
    refilling: bool  # False with `Tuning.endless`: pallets never run out


@dataclass
class PalletState:
    """Where each pallet's stock and availability stand, as picks and refills are committed."""

    stock: list[int]  # what is left after every committed pick
    ready_at: list[int]  # first timestep a standing pallet can be picked
    last_pick: list[int]  # latest committed pick
    place: dict[int, Cell]  # pallet -> the slot it stands in
    by_ring: list[dict[int, list[int]]]  # ring -> SKU -> pallets standing for it
    retiring: set[int] = field(default_factory=set)  # standing, but no new picks: waiting to be taken away
    blocking: set[int] = field(default_factory=set)  # pallets an unplannable order is short of


@dataclass
class Orders:
    """What is still owed, and how far the run has got."""

    waiting: list[int]  # orders nobody has taken yet, in the order they are offered
    left: Counter[int]  # demand not yet committed as picks
    fulfilled: int = 0
    done_at: int = 0  # the timestep after the last fulfil


@dataclass
class Setup:
    """Getting every pallet into place before picking can start."""

    jobs: list[int]  # the pallets not yet where they are going. Empty if the worklist was staged
    to_clear: list[int]  # pallets standing where the rings will be: moved aside before anything else
    hold_free: dict[int, list[Cell]]  # where cleared pallets can still wait, by facing
    # Each corridor is filled from both ends at once: (corridor, end) -> the slots still to
    # fill on its west and east sides, in the order they have to go in.
    zip: dict[tuple[int, str], dict[int, list[Cell]]]
    lane_free: dict[tuple[int, str], int]
    setup_done_at: int = 0


@dataclass
class Robots:
    """What each robot is doing."""

    sleep: list[int]  # a robot does nothing until this timestep


@dataclass
class Steering:
    """Everything a nudge (see `Solver.apply`) can change, and the decisions that read it."""

    schedule: list[tuple[int, tuple]]  # nudges still to come
    rank: int = 0  # the next choice (of order, corridor end or pallet to clear) is this far from the best
    no_job: int = 0  # this many laps carry no refill job


@dataclass
class JobDraft:
    """The refill job being planned inside a lap (see `Solver._job`)."""

    robot: int = 0  # the robot the job is for
    host: Chain | None = None
    snap: tuple | None = None
    pending: Any = None
    touched: set[int] = field(default_factory=set)


@dataclass
class Stats:
    """Counted for reports, never read to make a decision."""

    hauled: int = 0  # pallets hauled during setup
    pairs: int = 0  # setup trips that carried two pallets
    dug: int = 0  # refills of an enclosed pallet, which move the outer one in its row aside
    mid_lap: int = 0  # refill jobs done in the middle of a lap
    there_and_back: int = 0  # pallets taken to the bottom row and straight back
    refills_of: Counter[int] = field(default_factory=Counter)  # how often each pallet went to the bottom row
    orders_by_ring: list[int] = field(default_factory=list)


class Solver:
    """The ring solver: one run, from setup to the last fulfil.

    Its state is held in the groups defined above (`Facts`, `PalletState`, `Orders`, `Setup`,
    `Robots`, `Steering`, `JobDraft`, `Stats`), plus the ring layout (`lay`), the bookings
    (`fleet`) and the clock. The methods below are its decisions. `finished`, `score`,
    `advance`, `snapshot`, `restore`, `nudge` and `solution_text` implement
    `fleet.checkpoint.Checkpointable`.
    """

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
        target = targets(wl, lay)
        most: Counter[int] = Counter()
        for o in wl.orders:
            for s, n in Counter(o.skus).items():
                most[s] = max(most[s], n)
        self.facts = Facts(
            target=target,
            pallet_for={cell: p for p, cell in target.items()},
            nat={p.id: natural_side(p.position) for p in wl.pallets},
            sku=[p.sku for p in wl.pallets],
            cap=[wl.sku_capacities[p.sku] for p in wl.pallets],
            items=[tuple(Counter(o.skus).items()) for o in wl.orders],
            size=[len(o.skus) for o in wl.orders],
            most=most,
            rate={s: n / 26000 for s, n in wl.total_demand.items()},
            refilling=not self.tuning.endless,
        )
        self.setup = self._plan_setup()
        self.pallets = self._stand_pallets()
        waiting = list(range(len(wl.orders)))
        if self.tuning.seed is not None:
            random.Random(self.tuning.seed).shuffle(waiting)
        self.orders = Orders(waiting=waiting, left=Counter(wl.total_demand))
        self.robots = Robots(sleep=[0] * len(wl.robots))
        self.steering = Steering(schedule=[(int(t), tuple(nudge)) for t, nudge in self.tuning.nudges])
        self.draft = JobDraft()
        self.stats = Stats(orders_by_ring=[0] * len(self.pallets.by_ring))
        # The clock, kept here and not in `solve`, so that a run can stop, be saved, be
        # restored and carry on (fleet/checkpoint.py).
        self.now = 0
        self.idle_since = 0
        if not self.setup.jobs:
            self._close_the_shelf()

    def _plan_setup(self) -> Setup:
        wl, lay, target = self.wl, self.lay, self.facts.target
        jobs = [p for p, cell in target.items() if tuple(wl.pallets[p].position) != cell]
        to_clear = [
            p.id
            for p in wl.pallets
            if in_footprint(lay, tuple(p.position)) and target.get(p.id) != tuple(p.position)
        ]
        zip_: dict[tuple[int, str], dict[int, list[Cell]]] = {}
        lane_free: dict[tuple[int, str], int] = {}
        if lay.footprint is not None:
            pending = {target[p] for p in jobs}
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
                    zip_[(c, end)] = sides
                    lane_free[(c, end)] = 0
        hold_free = {nat: list(cells) for nat, cells in lay.hold.items()}
        return Setup(jobs=jobs, to_clear=to_clear, hold_free=hold_free, zip=zip_, lane_free=lane_free)

    def _stand_pallets(self) -> PalletState:
        wl, lay, facts = self.wl, self.lay, self.facts
        at = {cell: p for p, cell in facts.target.items()}
        place: dict[int, Cell] = {}
        by_ring: list[dict[int, list[int]]] = []
        for ring in range(len(lay.reach)):
            mine: dict[int, list[int]] = {}
            for cell, s in lay.slot_sku.items():
                if lay.ring_of[cell] in (ring, -1):
                    assert facts.sku[at[cell]] == s
                    mine.setdefault(s, []).append(at[cell])
                    place[at[cell]] = cell
            by_ring.append(mine)
        ready_at = [0] * len(wl.pallets)
        for p in self.setup.jobs:
            ready_at[p] = INF
        return PalletState(
            stock=list(facts.cap),
            ready_at=ready_at,
            last_pick=[-1] * len(wl.pallets),
            place=place,
            by_ring=by_ring,
        )

    def _close_the_shelf(self) -> None:
        """Every haul is booked, so the walls are final: robots carrying nothing can share
        distance fields computed once (see `Chain._distances`)."""
        self.fleet.shelf = frozenset(self.fleet.pallet_cell)

    # -- setup: as plain as it can be ---------------------------------------------
    #
    # One pallet a trip. Pull it out of its rack, let go and take hold again from the other
    # side if it has to be pushed from there, drive to where it is going, push it in. Nothing
    # here is tuned: it exists so that a whole run can be watched in the official testbench.

    def _allowed(self, p: int) -> bool:
        """An enclosed column fills from the top down, each pallet slid up the corridor from
        the bottom, so the one above must be in first."""
        cell = self.facts.target[p]
        if cell not in self.lay.slot_sku or cell in self.lay.open_side or cell[1] == TOP:
            return True
        above = (cell[0], cell[1] - 1)
        return all(self.facts.target[q] != above for q in self.setup.jobs)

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
        """Move a pallet off the ground the rings need, to wait three cells away.
        One that faces west waits on the floor west of ring A; one that faces east, in the
        gap. Each is set down held from the side it will be picked up from again."""
        here = self.fleet.robot_cell[robot]
        nearest = sorted(self.setup.to_clear, key=lambda p: self._far(here, self.fleet.pallet_cell[p]))
        skip, self.steering.rank = min(self.steering.rank, max(0, len(nearest) - 1)), 0
        for p in nearest[skip : skip + 6]:
            start, nat = self.fleet.pallet_cell[p], self.facts.nat[p]
            for hold in sorted(self.setup.hold_free[nat], key=lambda cell: self._far(cell, start))[:3]:
                chain = RingChain(self.fleet, robot, now)
                try:
                    chain.walk_to((start[0] - nat, start[1]))
                    chain.dock(p)
                    chain.walk_to((hold[0] - nat, hold[1]))
                    chain.leave_here(p)
                    chain.commit()
                except NoPlan:
                    continue
                self.setup.to_clear.remove(p)
                self.setup.hold_free[nat].remove(hold)
                self.stats.hauled += 1
                self.setup.setup_done_at = max(self.setup.setup_done_at, chain.t)
                return True
        return False

    @staticmethod
    def _far(a: Cell, b: Cell) -> int:
        return abs(a[0] - b[0]) + abs(a[1] - b[1])

    def _zip(self, robot: int, now: int) -> bool:
        """Fill the next slot on each side of a corridor in one trip. The robot
        carries one pallet on its west side and one on its east, drives in at one end of the
        corridor, sets down the deeper one and then the other. From the top a corridor fills
        from the middle upwards, from the bottom from the middle downwards, so both ends can
        be worked at once and a pallet never has to pass one already standing."""
        here = self.fleet.robot_cell[robot]
        lanes = [
            lane
            for lane, sides in self.setup.zip.items()
            if (sides[-1] or sides[1]) and self.setup.lane_free[lane] <= now
        ]
        lanes.sort(key=lambda lane: -len(self.setup.zip[lane][-1]) - len(self.setup.zip[lane][1]))
        skip, self.steering.rank = min(self.steering.rank, max(0, len(lanes) - 1)), 0
        for lane in lanes[skip : skip + 4]:
            c, end = lane
            items = [(self.setup.zip[lane][side][0], side) for side in (-1, 1) if self.setup.zip[lane][side]]
            for load in (items, *([[item] for item in items] if len(items) > 1 else [])):
                times = self._zip_trip(robot, now, here, c, end, load)
                if times is None:
                    continue
                for cell, side in load:
                    p = self.facts.pallet_for[cell]
                    self.setup.zip[lane][side].pop(0)
                    self.setup.jobs.remove(p)
                    self.pallets.ready_at[p] = times[p]
                    self.stats.hauled += 1
                self.stats.pairs += len(load) == 2
                self.setup.lane_free[lane] = max(times.values())
                self.setup.setup_done_at = max(self.setup.setup_done_at, self.fleet.free_at[robot])
                if not self.setup.jobs:
                    self._close_the_shelf()
                return True
        return False

    def _zip_trip(self, robot: int, now: int, here: Cell, c: int, end: str, load: list) -> dict | None:
        turning = [item for item in load if self.facts.nat[self.facts.pallet_for[item[0]]] != item[1]]
        if len(turning) > 1:
            return None  # only a robot holding nothing else can turn a pallet round
        order = sorted(
            load,
            key=lambda item: (
                item not in turning,
                self._far(here, self.fleet.pallet_cell[self.facts.pallet_for[item[0]]]),
            ),
        )
        chain = RingChain(self.fleet, robot, now)
        times = {}
        try:
            for cell, side in order:
                p = self.facts.pallet_for[cell]
                start, nat = self.fleet.pallet_cell[p], self.facts.nat[p]
                chain.walk_to((start[0] - nat, start[1]))
                chain.dock(p)
                if nat != side:
                    self._turn(chain, p, start, nat, (side, 0))
            chain.walk_to((c, 1 if end == "top" else self.lay.bottom))
            for cell, _ in sorted(load, key=lambda item: item[0][1], reverse=end == "top"):
                chain.walk_to((c, cell[1]))
                chain.leave_here(self.facts.pallet_for[cell])
                times[self.facts.pallet_for[cell]] = chain.t
            chain.commit()
        except NoPlan:
            return None
        return times

    def _haul(self, robot: int, now: int) -> bool:
        here = self.fleet.robot_cell[robot]
        if self.setup.to_clear:
            if self._clear(robot, now):
                return True
        elif any(sides[-1] or sides[1] for sides in self.setup.zip.values()):
            if self._zip(robot, now):
                return True
        else:
            todo = sorted(
                filter(self._allowed, self.setup.jobs),
                key=lambda p: self._far(here, self.fleet.pallet_cell[p]),
            )
            for p in todo[:6]:
                start = self.fleet.pallet_cell[p]
                cell = self.facts.target[p]
                push = self.lay.push_from[cell]
                nat = self.facts.nat[p]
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
                self.stats.hauled += 1
                self.setup.setup_done_at = max(self.setup.setup_done_at, chain.t)
                self.setup.jobs.remove(p)
                self.pallets.ready_at[p] = chain.t
                if not self.setup.jobs:
                    self._close_the_shelf()
                return True
        # Nothing to carry from here: get out of everyone's way.
        return here[1] != 0 and self._step_aside(robot, now, self.lay.pockets)

    def referee_worklist(self) -> Worklist:
        """The worklist the referee must be given to accept this run: the same one, except that
        any SKU the solver treated as never running out is given a huge capacity."""
        caps = tuple(10**6 if self.tuning.endless else c for c in self.wl.sku_capacities)
        return Worklist(self.wl.robots, caps, self.wl.pallets, self.wl.orders)

    # -- picking ---------------------------------------------------------------

    def _choose(self, ring: int, sku: int, n: int) -> int | None:
        """The standing pallet to take `n` of `sku` from: the emptiest that has enough."""
        best = None
        for p in self.pallets.by_ring[ring].get(sku, ()):
            if p in self.pallets.retiring:
                continue
            if self.tuning.endless:
                return p
            if self.pallets.stock[p] >= n and (
                best is None or self.pallets.stock[p] < self.pallets.stock[best]
            ):
                best = p
        return best

    def _stops(self, order: int, ring: int) -> list[tuple[Cell, Cell, int, int]] | None:
        """(standing cell, pallet cell, how many, pallet) for one lap, in walking order: down the
        west corridor, round the bottom, up the east. None if some SKU is short."""
        down_x = self.lay.down[ring]
        stops = []
        for s, n in self.facts.items[order]:
            p = self._choose(ring, s, n)
            if p is None:
                return None
            cell = self.pallets.place[p]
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
                        if self.draft.touched & {q for _, _, _, q in stops[k:]}:
                            chain.restore(self.draft.snap)
                        else:
                            pending = self.draft.pending
                chain.walk_to(stand, stay=n)
                if chain.t < self.pallets.ready_at[p]:
                    if self.pallets.ready_at[p] - chain.t > 5:
                        return None  # it is away at the bottom row: the other ring has one
                    chain.wait_until(self.pallets.ready_at[p])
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
        for order in self.orders.waiting[: self.tuning.look]:
            for ring in range(len(self.lay.reach)):
                planned = self._lap(robot, now, order, ring)
                if planned is not None:
                    cost = planned[0].t - self.facts.size[order]  # everything but the picks themselves
                    found.append((cost, len(found), order, ring, planned))  # ties: the first found
        best = None
        if found:
            found.sort(key=lambda entry: entry[:2])
            cost, _, order, ring, planned = found[min(self.steering.rank, len(found) - 1)]
            self.steering.rank = 0
            best = (cost, *planned, order, ring)
        if best is None:
            # No order can be planned. If that is for want of stock, go and see to it.
            if self.facts.refilling:
                for order in self.orders.waiting[: self.tuning.look]:
                    for ring in self.pallets.by_ring:
                        for s, n in self.facts.items[order]:
                            self.pallets.blocking.update(
                                p for p in ring.get(s, ()) if self.pallets.stock[p] < n
                            )
            if self.facts.refilling and self._job(robot, now):
                return True
            # Left somewhere in the ring by setup, with nothing it can plan: go and rest on row 0.
            return self.fleet.robot_cell[robot][1] != 0 and self._step_aside(robot, now, self.lay.pockets)
        _, chain, stops, pending, order, ring = best
        if self.steering.no_job:
            self.steering.no_job -= 1
        elif self.facts.refilling:
            with_job = self._lap(robot, now, order, ring, job=True)
            if with_job is not None and with_job[2] is not None:
                chain, stops, pending = with_job
        picked_at = {cell: t for t, kind, cell in chain.acts if kind == "pick"}  # the last pick of each
        try:
            chain.commit()
        except NoPlan:
            return False
        self.orders.waiting.remove(order)
        for _, cell, n, p in stops:
            self.pallets.stock[p] -= n
            self.orders.left[self.facts.sku[p]] -= n
            self.pallets.last_pick[p] = max(self.pallets.last_pick[p], picked_at[cell])
        if pending is not None:
            pending()
            self.stats.mid_lap += 1
        for _, _, _, p in stops:
            if p in self.pallets.place:
                self._maybe_retire(ring, p)
        self.orders.fulfilled += 1
        self.stats.orders_by_ring[ring] += 1
        self.orders.done_at = max(self.orders.done_at, chain.t)
        return True

    def _maybe_retire(self, ring: int, p: int) -> None:
        """Stop picking from a nearly empty pallet once a fuller one of its SKU stands."""
        others = [
            q
            for q in self.pallets.by_ring[ring][self.facts.sku[p]]
            if q != p and q not in self.pallets.retiring
        ]
        if others and self.pallets.stock[p] < self.tuning.dregs and self.orders.left[self.facts.sku[p]] > 0:
            self.pallets.retiring.add(p)

    # -- refilling ---------------------------------------------------------------
    #
    # A low pallet is taken to the bottom row and brought straight back while the other ring's
    # stands in for it (`_there_and_back`).

    def _beside(self, cell: Cell) -> Cell:
        """Where the runner stands to push a pallet into `cell`, or pull it out."""
        return (cell[0] + self.lay.open_side[cell], cell[1])

    def _low(self, sku: int) -> float:
        return self.facts.rate[sku] * self.tuning.lead + self.facts.most[sku]

    # A refill job is planned either on a chain of its own or in the middle of a lap, when the
    # robot is at the bottom of the ring anyway. `_there_and_back` doesn't know which: it asks
    # `_job_chain` for the chain, and hands `_finish` what to record once it is booked.

    def _job_chain(self, now: int) -> Chain:
        return (
            self.draft.host if self.draft.host is not None else RingChain(self.fleet, self.draft.robot, now)
        )

    def _undo(self, chain: Chain) -> None:
        if chain is self.draft.host:
            chain.restore(self.draft.snap)

    def _finish(self, chain: Chain, done, touched: set[int]) -> bool:
        if chain is self.draft.host:
            self.draft.pending, self.draft.touched = done, touched
            return True
        try:
            chain.commit()
        except NoPlan:
            return False
        done()
        return True

    def _job(self, robot: int, now: int, host: Chain | None = None) -> bool:
        """Plan one refill job for this robot, the most pressing there is. With `host`, its
        steps are added to that chain and `self.draft.pending` is what to record after the commit."""
        self.draft.robot, self.draft.host, self.draft.pending, self.draft.touched = robot, host, None, set()
        self.draft.snap = host.snapshot() if host is not None else None
        ok = self._there_and_back(now)
        self.draft.host = None
        return ok

    def _there_and_back(self, now: int) -> bool:
        """Take a low pallet to the bottom row and bring it straight back, while
        the other ring's stands in for it. Only if the SKU's standing pallets together can't
        cover what is still to come: a pallet that is merely the emptier of two is left alone.

        A pallet in an outer column is pulled out sideways. One in an enclosed column comes
        out through the outer slot in its row: the outer pallet is set down two rows up the
        floor, and put back afterwards."""
        due = []
        for r, ring in enumerate(self.pallets.by_ring):
            for s, standing in ring.items():
                total = sum(
                    self.pallets.stock[q]
                    for q in {q for other in self.pallets.by_ring for q in other.get(s, ())}
                )
                for p in standing:
                    # Ring A is the only one with the single-pallet SKUs, so every order that
                    # needs one of those is picked there whatever the other ring holds: its
                    # pallets are judged on their own, against about half of what is to come.
                    short = self.orders.left[s] > total or (
                        r == 0 and self.orders.left[s] / 2 > self.pallets.stock[p]
                    )
                    wanted = p in self.pallets.blocking or (short and self.pallets.stock[p] < self._low(s))
                    if wanted and self.pallets.ready_at[p] <= now:
                        due.append(
                            (p not in self.pallets.blocking, self.pallets.stock[p] / self.facts.rate[s], p)
                        )
        occupant = {cell: p for p, cell in self.pallets.place.items()}
        for *_, p in sorted(set(due))[:4]:
            slot = self.pallets.place[p]
            y = slot[1]
            chain = self._job_chain(now)
            q = None
            q_back = 0
            try:
                if slot in self.lay.shared:
                    below = self.lay.push_from[slot]
                    middle = self.lay.down[0] + 6
                    chain.walk_to(below)
                    chain.wait_until(self.pallets.last_pick[p] + 1)
                    chain.dock(p)
                    chain.walk_to((middle if slot[1] == 0 else slot[0], 39))
                    chain.walk_to(below)
                    chain.leave_here(p)
                    at = chain.t
                elif slot in self.lay.open_side:
                    side = self.lay.open_side[slot]
                    chain.walk_to(self._beside(slot))
                    chain.wait_until(self.pallets.last_pick[p] + 1)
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
                    if q is not None and self.pallets.ready_at[q] > now:
                        raise NoPlan("the outer pallet is itself away, or about to be")
                    aside = max(1, y - 2)  # never row 0: robots rest there
                    if (near, aside) in self.lay.slot_sku:
                        aside = y - 1  # a single stands at the top of the gap
                    # (One row can't be done at all: the third from the top beside the gap,
                    # where there is nowhere to set the outer pallet down. The layout puts
                    # each column's calmest SKUs at the top, so it has not been needed.)
                    if q is not None:
                        chain.walk_to((near, y))
                        chain.wait_until(self.pallets.last_pick[q] + 1)
                        chain.dock(q)
                        chain.walk_to((far, aside))
                        chain.undock(q)
                    chain.walk_to((corridor, y))
                    chain.wait_until(self.pallets.last_pick[p] + 1)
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
                self.pallets.stock[p] = self.facts.cap[p]
                self.pallets.ready_at[p] = at
                self.pallets.blocking.discard(p)
                self.stats.refills_of[p] += 1
                if q is not None:
                    self.pallets.ready_at[q] = q_back
                    self.stats.dug += 1
                self.stats.there_and_back += 1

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
            while self.steering.schedule and self.steering.schedule[0][0] <= now:
                self.apply(self.steering.schedule.pop(0)[1])
            if until is not None and now >= until:
                return f
            for r in robots:
                if f.free_at[r] > now or self.robots.sleep[r] > now:
                    continue
                acted = self._haul(r, now) if self.setup.jobs else self._pick(r, now)
                if acted:
                    self.idle_since = now
                else:
                    self.robots.sleep[r] = now + self.tuning.nap
                if self.finished():
                    break
            if now - self.idle_since > 600 and all(f.free_at[r] <= now for r in robots):
                raise RuntimeError(f"stuck at timestep {now}: {self.orders.fulfilled} orders done")
            if now > give_up_at:
                raise RuntimeError(f"still running at timestep {now}: {self.orders.fulfilled} orders done")
            now = max(now + 1, min(max(f.free_at[r], self.robots.sleep[r]) for r in robots))
        self.now = now
        f.cutoff = self.score()
        return f

    # -- the checkpoint search's contract (fleet/checkpoint.py) ---------------------------

    # Never changed after `__init__`, so shared between a solver and its snapshots.
    FIXED = ("wl", "tuning", "fleet", "lay", "facts")

    def finished(self) -> bool:
        if self.tuning.setup_only:
            return not self.setup.jobs
        return not self.orders.waiting

    def score(self) -> int:
        return self.setup.setup_done_at if self.tuning.setup_only else self.orders.done_at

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
        """This moment, to come back to with `restore` (part of `Checkpointable`).

        Two parts: the solver's own state, deep-copied, and the bookings, which it hands to
        `Fleet.snapshot` with the clock. The fleet saves itself because only it knows which of
        its tables a snapshot can share instead of copying (see `Fleet`). What `FIXED` names
        never changes during a run, so it is shared, not copied.
        """
        state = {k: v for k, v in self.__dict__.items() if k not in self.FIXED}
        return copy.deepcopy(state), self.fleet.snapshot(self.now)

    def restore(self, snapshot: tuple[dict, dict]) -> None:
        """Go back to a `snapshot`: the solver's state from its copy, the bookings by `Fleet.restore`.

        Both copy again, so one snapshot can be restored many times.
        """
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
            self.robots.sleep[robot] = max(self.now, self.fleet.free_at[robot], self.robots.sleep[robot]) + n
        elif kind == "rank":
            self.steering.rank = int(numbers[0])
        elif kind == "no_job":
            self.steering.no_job = int(numbers[0])
        else:
            raise ValueError(f"unknown nudge {nudge!r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fleet.rings", description=__doc__.split("\n")[0])
    ap.add_argument("--worklist", type=Path, default=Path("worklists/BIG_ORDER.txt"))
    ap.add_argument("--out", type=Path, default=Path("solutions"))
    # Only 2: kept so the commands recorded in SUBMISSIONS and STORYTELLING still run.
    ap.add_argument("--rings", type=int, choices=(2,), default=2, help=argparse.SUPPRESS)
    ap.add_argument("--look", type=int, default=4)
    ap.add_argument("--endless", action="store_true", help="pallets never run out (a bound)")
    ap.add_argument("--staged", action="store_true", help="start with setup already done")
    ap.add_argument("--seed", type=int, help="shuffle the order the orders are offered in")
    ap.add_argument("--gap", type=int, choices=(2, 3), default=2, help="cells between the rings")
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
        stopped = f" STOPPED EARLY ({stuck}): {solver.orders.fulfilled} of {len(wl.orders)} orders"
        solver.fleet.cutoff = solver.orders.done_at
    args.out.mkdir(parents=True, exist_ok=True)
    seeded = f"_gap{args.gap}" + ("" if args.seed is None else f"_seed{args.seed}")
    name = f"rings-{args.rings}{seeded}" + "".join(
        f"_{flag}" for flag in ("endless", "staged", "honest") if getattr(args, flag)
    )
    told = solver.referee_worklist()
    if told != load_worklist(args.worklist):
        (args.out / f"{name}_worklist.txt").write_text(dump_worklist(told))
        print(f"NOT the real worklist: score it against {args.out}/{name}_worklist.txt")
    (args.out / f"{name}_{solver.orders.done_at}.txt").write_text(solver.fleet.solution_text())
    done = solver.fleet.done_actions()
    moves = sum(1 for a in done if a[2] == "move")
    orders = max(1, solver.orders.fulfilled)
    if solver.stats.hauled:
        print(
            f"setup: {solver.stats.hauled} pallets hauled by timestep {solver.setup.setup_done_at}"
            + (f", {solver.stats.pairs} trips carried two" if solver.stats.pairs else "")
        )
    if solver.facts.refilling:
        print(
            f"pallets taken to the bottom row and back: {solver.stats.there_and_back}, "
            f"{solver.stats.dug} of them from enclosed columns; {solver.stats.mid_lap} jobs done mid-lap; "
            f"orders picked in each ring: {solver.stats.orders_by_ring}"
        )
    print(
        f"{solver.orders.done_at} timesteps{stopped}; per order: {moves / orders:.1f} moves, "
        f"{(solver.orders.done_at * len(wl.robots) - len(done)) / orders:.1f} idle; "
        f"{solver.fleet.searches} path searches -> {args.out}/{name}_{solver.orders.done_at}.txt"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
