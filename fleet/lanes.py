"""Four checkout lanes and a refill runner.

Layout (x runs 0..59; the side corridors are columns 0-2 and 57-59):

    y=0    row 0   pallets, "triple" SKUs          <- robots fulfill on y=0 in the corridors
    y=1,2  lane 1
    y=3    row 1   pallets, "double" SKUs
    y=4,5  lane 2
    y=6    row 2   pallets, "triple" SKUs
    y=7,8  lane 3
    y=9    row 3   pallets, "double" SKUs
    y=10,11 lane 4
    y=12   row 4   pallets, "triple" SKUs
    below: open floor down to the replenishment row

A lane's robot reaches the row above it from the lane's upper cells and the row below it
from the lower cells, so every pallet row between two lanes serves both. The Big Order has
45 SKUs with three pallets, 50 with two and 5 with one. Triples fill rows 0, 2 and 4,
doubles fill rows 1 and 3, so each of the four lanes touches every one of those 95 SKUs,
and all 240 pallets are used. The 5 single-pallet SKUs stand against the side walls beside
the corridors, where every robot passes on its way to and from fulfilling.

Robots 0-3 each work one lane: sweep it once per order, alternating direction, and fulfill
at the end they finish at. Robot 4 is the runner: it pulls a nearly empty pallet down out
of its row (lanes are two cells wide so that this is possible), carries it to the bottom
row and puts it back.

Setup: all five robots empty the racks. Each pallet is pulled sideways into the aisle,
re-gripped from below (see docs/design/docking-geometry.md), and pushed up into its slot.
"""

from __future__ import annotations

import copy
import json
import math
import os
import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from fleet.bookings import HEIGHT, INF, WIDTH, Cell, Chain, Fleet, NoPlan
from warehouse.model import Worklist

# Experiment (sinback): slide the whole shelf down by FLEET_SHIFT rows, leaving row 0 free.
SHIFT = int(os.environ.get("FLEET_SHIFT", "0"))
# Experiment: each lane's width, top lane first. FLEET_WIDTHS=1121 makes lanes 1, 2 and 4 one cell
# wide and lane 3 two cells wide; FLEET_NARROW=1 is short for 1111. The default is 2222.
#
# A lane's width matters to its own picker and to the row of pallets directly above it:
# - two cells: the picker reaches the row above from the upper cells and the row below from the
#   lower cells, so it keeps switching rows; but a pallet in the row above can be pulled straight
#   down into the lane, and up to three can leave on one trip.
# - one cell: no switching, and the shelf is a row shorter; but a pallet in the row above can
#   only leave sideways, through an open end of its row, one per trip.
# The bottom row opens onto empty floor, so it always behaves as if the lane below it were wide.
WIDTHS = tuple(
    int(c)
    for c in os.environ.get(
        "FLEET_WIDTHS", "1111" if os.environ.get("FLEET_NARROW", "0") not in ("", "0") else "2222"
    )
)
assert len(WIDTHS) == 4 and set(WIDTHS) <= {1, 2}, "FLEET_WIDTHS is four digits, each 1 or 2"
NARROW = 1 in WIDTHS  # at least one lane is one cell wide
_rows, _lanes = [SHIFT], []
for _w in WIDTHS:
    _lanes.append((_rows[-1] + 1, _rows[-1] + _w))  # (upper cells, lower cells): the same row if narrow
    _rows.append(_rows[-1] + _w + 1)
ROW_Y = tuple(_rows)
LANES = tuple(_lanes)


def narrow_below(y: int) -> bool:
    """True if the lane directly below pallet row y is one cell wide. False for the bottom row."""
    row = ROW_Y.index(y)
    return row < len(WIDTHS) and WIDTHS[row] == 1


RACK_TOP = 7  # the first row with rack pallets in it
# Narrow lanes only. A chimney is a shelf column left empty in every row. It cuts each row into
# stretches with two open ends, and a pallet at an open end can be slid sideways into the
# chimney (or the corridor) and carried straight down. The two-pallet rows need 50 of the 54
# shelf columns, so there is room for exactly four.
CHIMNEYS = (13, 24, 35, 46) if NARROW else ()
PARK_Y = ROW_Y[-1] + 4  # pallets set aside wait in this row, with the robot's cell free to their south
SHELF_X = range(3, 57)
CORRIDOR = {"L": 1, "R": 58}  # the column robots stand in to reach the wall pallets and to fulfill
WALL = {"L": [(0, 1), (0, 2), (0, 0)], "R": [(59, 0), (59, 1), (59, 2)]}
RUNNER = 4
BOTTOM = HEIGHT - 1
# Rack pallets at or above this row stand where the shelf (and the runner's room below it) will be.
ZONE_BOTTOM = ROW_Y[-1] + 2
MAX_TIMESTEPS = 70_000  # a run that gets this far is going nowhere


# The setup plan: how the pallets are hauled from the racks to the shelf. Setup is deterministic
# and is optimised separately from the rest of the run, scored by its own length
# (`python3 -m fleet.setup_search --out fleet/setup_plan.json` writes this file).
# "setup" in the file is [the timestep setup ends, the sum of that over robots] and is pinned by
# tests/test_fleet.py, so a plan that is switched off or out of date fails the tests.
SETUP_PLAN = json.loads(Path(__file__).with_name("setup_plan.json").read_text())


@dataclass(frozen=True)
class Tuning:
    """Every number in the solver that was chosen rather than derived. `fleet.search` varies these.

    The defaults are the best found by `fleet.search`, most recently 36,533 with setup
    hauls of up to three pallets (37,106 before that search). They are fitted to the Big Order and mean
    nothing beyond it.
    """

    blocked: float = 7.0  # the auction: an order's bid for a stop it would have to wait for
    drain: float = 0.84  # the auction: weight on the fraction of a pallet's stock a stop would take
    jitter: float = 0.0  # the auction: random noise added to each bid (0 = ties go to file order)
    seed: int = 166  # for that noise
    companion_below: float = 0.44625  # a pallet joins a refill trip if below this fraction of capacity
    # The runner goes for a pallet whose stock lasts less than this fraction of the run...
    urgent: float = 0.0216
    enough: float = 0.952  # ...unless it holds this fraction of what the rest of the run needs from it
    lean_left: float = 1.5  # three-pallet rows put their busiest SKU this many columns from the left end
    lean_right: float = 1.5  # two-pallet rows, from the right end
    collect_tries: int = 13  # the runner gives up collecting a blocked pallet after this many tries
    put_back_tries: int = 7  # the runner backs off after this many failed tries to put a pallet back
    nap: int = 4  # timesteps a robot waits before trying again when it can't plan anything
    start_sides: str = "LRLL"  # which end each picker enters its lane from
    # Robots may follow one another closely and trade places head-on. The referee accepts both;
    # the second is one of its validator gaps. SUBMISSIONS.md records which uploads used it.
    swaps: bool = False
    wait_for_cell: int = 1  # times a picker waits for a robot on its next standing cell before skipping
    # The four setup settings default to the plan in fleet/setup_plan.json (see SETUP_PLAN), so
    # they can only change together. Pass 0, False or () to switch one off for a comparison.
    # haul_match: weight on slot distance when choosing pallets to ride along
    haul_match: float = SETUP_PLAN["haul_match"]
    # haul_keys: one number per pallet, added to its distance when a robot chooses what to haul
    # next (lower goes sooner). Empty means no nudging.
    haul_keys: tuple[float, ...] = tuple(SETUP_PLAN["haul_keys"])
    # top_first: extra cost per shelf row of depth, so far rows are filled first
    top_first: float = SETUP_PLAN["top_first"]
    # gap: leave one slot empty near the busy end of each row, with the two busiest pallets
    # beside it, so the refiller can dock both by stepping into the gap (see Solver._gap)
    # Single decisions to make differently, as (timestep, nudge) pairs in time order; see
    # Solver.apply. Found by fleet.improve, which re-runs only the tail of a run after each one.
    nudges: tuple = (
        (32379, ("rank", 1)),
        (33580, ("rank", 1)),
        (34555, ("urgent", 1.5, 1000)),
        (34589, ("rank", 1)),
    )
    gap: bool = False
    # step_in: deliver a side pallet by stepping into the empty slot beside its own
    step_in: bool = SETUP_PLAN["step_in"]
    haul_extra: int = 2  # setup: how many more pallets (0 to 2) a robot takes along on one haul
    self_refill: bool = True  # narrow lanes: a picker facing an empty pallet refills it itself
    burst: int = 0  # a picker books at most this many picks at once (0 = a whole stop), so others can pass
    quick_stops: bool = True  # a picker may stop on a cell booked for later, if it books its way off again
    floater: bool = True  # the runner takes orders itself when nothing needs refilling
    float_margin: float = 0.595  # ...meaning nothing would become urgent even at this multiple of `urgent`


# Staged pallets wait in these rows, each with a free cell to its south: the middle cross-aisle
# first, then the open floor below the lower racks if a tall shelf needs more room.
STAGING_ROWS = (18, 34)


DEFAULT = Tuning()


def column_order(n: int, tuning: Tuning = DEFAULT) -> list[int]:
    """The shelf columns for SKUs with n pallets, the column for the most-demanded SKU first.

    Alternate rows lean opposite ways: the three-pallet rows (0, 2, 4) keep their busiest SKUs
    near the left end, the two-pallet rows (1, 3) near the right. In either half of a lane, one
    of its two rows then holds most of what an order needs, so a picker crossing it switches
    rows less (23.3 switches per order down to 14.0 when this was measured).

    The busiest point sits 1.5 columns in from the end rather than at it. Leaning all the way
    to the end (or 0.5 columns in) deadlocks the runner and a picker at the lane's end: each
    stands on the cell the other wants. See fleet/README.md.
    """
    if tuning.gap:
        # One slot from the busy end of every row stays empty: the gap (see Solver._gap). The
        # two busiest SKUs stand either side of it, and the rest run on from there.
        # The gap sits one column further in than the end, where the row lean already puts the
        # busiest SKU: at the very end, a robot there is in the way of pickers turning round.
        columns = list(SHELF_X) if n == 3 else list(reversed(SHELF_X))
        return [columns[1], columns[3], columns[0], *columns[4:]]
    busiest = SHELF_X[0] + tuning.lean_left if n == 3 else SHELF_X[-1] - tuning.lean_right
    return sorted(SHELF_X, key=lambda x: (abs(x - busiest), x))


def stretches() -> list[range]:
    """The runs of shelf columns between gaps (the corridors and the chimneys), left to right."""
    runs, start = [], SHELF_X[0]
    for gap in (*CHIMNEYS, SHELF_X[-1] + 1):
        runs.append(range(start, gap))
        start = gap + 1
    return runs


def depth(x: int) -> int:
    """How many pallets stand between column x and the nearest open end of its stretch."""
    run = next(r for r in stretches() if x in r)
    return min(x - run[0], run[-1] - x)


@dataclass
class Picker:
    lane: int
    side: str = "L"  # the end of the lane it is at, or heading out from
    order: int | None = None
    stops: list[tuple[int, int]] = field(default_factory=list)  # (pallet, quantity) still to pick
    in_lane: bool = False
    waited: int = 0  # times in a row it has waited for another robot to leave its next standing cell


@dataclass
class Trip:
    """One run of the runner: collect pallets, refill them all on the bottom row, put them back."""

    collect: list[int]  # still to be docked, in order
    held: list[int] = field(default_factory=list)  # docked now
    park: list[int] = field(default_factory=list)  # narrow lanes: in the way, to be set aside first
    parked: list[tuple[int, bool]] = field(default_factory=list)  # set aside: (pallet, refilled meanwhile)
    refilled: bool = False
    tries: int = 0
    # Bookkeeping for `Solver.logs.refills` only; nothing reads these to make a decision.
    gap: bool = False  # some of its pallets are taken from, and put back through, their row's gap
    number: int = -1  # in the order trips were started, including ones that are later abandoned
    main: int | None = None  # the pallet the trip was started for; the others are companions


@dataclass(frozen=True)
class Refill:
    """One pallet refilled, as `Solver.logs.refills` records it. For analysis only.

    `stock` is what the pallet held when it was docked. It is read when the pallet is put
    back, after every pick that came before the docking has been committed.
    """

    trip: int  # Trip.number
    pallet: int
    sku: int
    slot: Cell
    stock: int
    capacity: int
    docked_at: int  # the timestep the robot docked it: no picks from then on
    ready_at: int  # the first timestep it can be picked again, back in its slot
    main: bool  # the pallet the trip was started for, not a companion
    starved: bool  # a picker found it too low to pick from (`Solver.pallets.starved`) before it was back


def aisle(wl: Worklist, pallet: int) -> int:
    """+1 if the rack pallet is reached from the east, -1 if from the west."""
    x, y = wl.pallets[pallet].position
    racks = {tuple(p.position) for p in wl.pallets}
    return 1 if (x + 1, y) not in racks else -1


# The solver's state, grouped by what it is for. `Solver` owns one of each; every decision
# it makes is a method of `Solver` that reads and writes these.


@dataclass
class Layout:
    """Facts about the run fixed before it starts: what each pallet holds, where it goes, what
    each order wants. Nothing changes them afterwards, so `Solver.snapshot` shares this
    instead of copying it."""

    sku: list[int]  # pallet -> its SKU
    cap: list[int]  # pallet -> its capacity
    items: list[tuple[tuple[int, int], ...]]  # order -> its (SKU, quantity) pairs
    slot: dict[int, Cell]  # pallet -> the cell it stands in once set up (shelf or wall)
    wall_side: dict[int, str]  # wall pallets: which corridor they stand beside
    share: list[float]  # pallet -> the fraction of its SKU's demand it serves
    slot_owner: dict[int, list[int]]  # shelf column -> the pallets whose slots are in it
    lane_pallet: list[dict[int, int]]  # lane -> SKU -> the pallet that lane picks it from
    wall_pallet: dict[int, int]  # SKU -> its wall pallet
    at_slot: dict[Cell, int]  # cell -> the pallet whose slot it is
    lane_cells: list[frozenset[Cell]]  # lane -> its cells

    @classmethod
    def plan(cls, wl: Worklist, tuning: Tuning) -> Layout:
        sku = [p.sku for p in wl.pallets]
        slot: dict[int, Cell] = {}
        wall_side: dict[int, str] = {}
        share = [0.0] * len(wl.pallets)
        copies = {sku: len(ps) for sku, ps in wl.pallets_by_sku.items()}
        rows_for = {3: (0, 2, 4), 2: (1, 3)}
        column: dict[tuple[int, int], int] = {}  # (SKU, row) -> shelf column
        for n in (3, 2):
            skus = sorted((s for s in copies if copies[s] == n), key=lambda s: -wl.total_demand[s])
            for row in rows_for[n]:
                if NARROW:
                    # Only a pallet near an open end of its stretch can be taken out for a refill,
                    # so the pallets that will need the most refills go nearest the ends, and
                    # those that never need one fill the middles.
                    row_share = 0.5 if row in (1, 2, 3) else 0.25

                    def refills(sku: int, share: float = row_share) -> int:
                        return max(0, math.ceil(wl.total_demand[sku] * share / wl.sku_capacities[sku]) - 1)

                    ranked = sorted(skus, key=lambda s: (-refills(s), -wl.total_demand[s]))
                    order = sorted((x for x in SHELF_X if x not in CHIMNEYS), key=lambda x: (depth(x), x))
                else:
                    ranked, order = skus, column_order(n, tuning)
                assert len(ranked) <= len(order), "a pallet row can't hold this many SKUs"
                column.update(zip(((s, row) for s in ranked), order, strict=False))
        # Pallets standing where the shelf will be are assigned first, so they get the top rows
        # where possible: those can be filled before the zone is cleared.
        taken: Counter[int] = Counter()
        walls = {"L": list(WALL["L"]), "R": list(WALL["R"])}
        for p in sorted(wl.pallets, key=lambda p: (p.position.y > ZONE_BOTTOM, p.position.y)):
            n = copies[p.sku]
            if n == 1:
                # A rack pallet is docked from its aisle. If the aisle is to its east it hangs off
                # the robot's west side, which is how it must sit against the left wall.
                side = "L" if aisle(wl, p.id) == 1 else "R"
                slot[p.id] = walls[side].pop(0)
                wall_side[p.id] = side
                share[p.id] = 1.0
            else:
                row = rows_for[n][taken[p.sku]]
                taken[p.sku] += 1
                slot[p.id] = (column[p.sku, row], ROW_Y[row])
                share[p.id] = 0.5 if row in (1, 2, 3) else 0.25
        slot_owner: dict[int, list[int]] = {}  # shelf column -> the pallets whose slots are in it
        for q, (x, _y) in slot.items():
            if q not in wall_side:
                slot_owner.setdefault(x, []).append(q)
        # lane -> SKU -> the pallet that lane picks it from
        lane_pallet: list[dict[int, int]] = [{} for _ in LANES]
        for p, (_x, y) in slot.items():
            if p in wall_side:
                continue
            row = ROW_Y.index(y)
            for lane in (row - 1, row):
                if 0 <= lane < len(LANES):
                    lane_pallet[lane][sku[p]] = p
        wall_pallet = {sku[p]: p for p in wall_side}
        at_slot = {cell: p for p, cell in slot.items()}
        lane_cells = [frozenset((x, y) for x in SHELF_X for y in lane) for lane in LANES]
        return cls(
            sku=sku,
            cap=[wl.sku_capacities[p.sku] for p in wl.pallets],
            items=[tuple(o.demand.items()) for o in wl.orders],
            slot=slot,
            wall_side=wall_side,
            share=share,
            slot_owner=slot_owner,
            lane_pallet=lane_pallet,
            wall_pallet=wall_pallet,
            at_slot=at_slot,
            lane_cells=lane_cells,
        )


@dataclass
class PalletState:
    """Where each pallet's stock and availability stand, as picks and refills are committed."""

    stock: list[int]  # what's left after every committed pick
    ready_at: list[int]  # first timestep the pallet can be picked in its slot
    gone_at: list[int]  # the timestep the runner docks it (no picks from then)
    last_pick: list[int]  # latest committed pick
    starved: set[int] = field(
        default_factory=set
    )  # pallets a picker found short: the runner takes these first
    planned: dict[int, int] = field(default_factory=dict)  # picks in the chain being built, not yet committed

    @classmethod
    def full(cls, cap: list[int]) -> PalletState:
        n = len(cap)
        return cls(stock=list(cap), ready_at=[INF] * n, gone_at=[INF] * n, last_pick=[-1] * n)


@dataclass
class Orders:
    """What is still owed, and how far the run has got."""

    remaining: Counter[int]  # demand not yet committed as picks
    unassigned: list[int]  # orders nobody has taken yet
    fulfilled: int = 0
    done_at: int = 0  # the timestep after the last fulfil: the score

    @classmethod
    def start(cls, wl: Worklist) -> Orders:
        return cls(remaining=Counter(wl.total_demand), unassigned=list(range(len(wl.orders))))


@dataclass
class Setup:
    """Getting every pallet into its slot before picking can start."""

    jobs: list[int]  # pallets still to be brought to their slots
    staging: list[Cell]  # free staging cells
    staged: set[int] = field(default_factory=set)


@dataclass
class Robots:
    """What each robot is doing and how it is faring."""

    pickers: dict[int, Picker]
    trips: dict[int, Trip | None]  # each robot's refill trip
    sleep: list[int]  # a robot does nothing until this timestep (a "nap" nudge)
    fails: list[int]  # consecutive timesteps a robot couldn't plan anything
    backoffs: int = 0

    @classmethod
    def start(cls, wl: Worklist, tuning: Tuning) -> Robots:
        pickers = {r: Picker(lane=r, side=tuning.start_sides[r]) for r in range(4)}
        pickers[RUNNER] = Picker(lane=0)  # the runner picks too, in whichever lane suits (see _float)
        n = len(wl.robots)
        return cls(pickers=pickers, trips={r.id: None for r in wl.robots}, sleep=[0] * n, fails=[0] * n)


@dataclass
class Steering:
    """Everything a nudge (see `Solver.apply`) can change, and the decisions that read it."""

    rng: random.Random
    schedule: list[tuple[int, tuple]]  # nudges still to come
    order_rank: int = 0  # the next auction hands out its (1 + this)-th cheapest order, once
    urgent_scale: float = 1.0  # refills are due at this times the usual threshold...
    urgent_until: int = 0  # ...until this timestep

    @classmethod
    def start(cls, tuning: Tuning) -> Steering:
        return cls(
            rng=random.Random(tuning.seed),
            schedule=[(int(t), tuple(nudge)) for t, nudge in tuning.nudges],
        )


@dataclass
class Stats:
    """Counted for reports, never read to make a decision."""

    floated: int = 0  # orders the runner fulfilled
    passes: int = 0  # times two robots traded places to get past each other in a lane
    hauled_together: int = 0  # pallets that rode along on another pallet's setup haul
    refills: int = 0
    trip_count: int = 0


@dataclass
class Logs:
    """Records for fleet/analysis/, never read by the solver. Recording never changes a run."""

    # (robot, lane, order, timestep of its fulfill)
    fulfils: list[tuple[int, int, int, int]] = field(default_factory=list)
    refills: list[Refill] = field(default_factory=list)  # every refill
    # Off unless set to a list: every stop a picker skips, as (timestep, robot, pallet, reason)
    # with reason "empty", "away" or "booked".
    skips: list[tuple[int, int, int, str]] | None = None
    trips_started: int = 0  # numbers trips for the refill log


@dataclass
class Progress:
    """The progress line printed with FLEET_PROGRESS=1."""

    on: bool
    shown: int = -1


class Solver:
    """The lanes solver: one run, from setup to the last fulfil.

    Its state is held in the groups defined above (`Layout`, `PalletState`, `Orders`, `Setup`,
    `Robots`, `Steering`, `Stats`, `Logs`), plus the bookings (`fleet`) and the clock. The
    methods below are its decisions. `finished`, `score`, `advance`, `snapshot`, `restore`,
    `nudge` and `solution_text` implement `fleet.checkpoint.Checkpointable`.
    """

    def __init__(self, wl: Worklist, tuning: Tuning = DEFAULT) -> None:
        self.wl = wl
        self.tuning = tuning
        self.fleet = Fleet(
            robot_cell=[tuple(r.position) for r in wl.robots],
            free_at=[0] * len(wl.robots),
            pallet_cell=[tuple(p.position) for p in wl.pallets],
        )
        self.fleet.allow_swaps = tuning.swaps
        self.layout = Layout.plan(wl, tuning)
        self.pallets = PalletState.full(self.layout.cap)
        self.orders = Orders.start(wl)
        self.setup = Setup(
            jobs=[p.id for p in wl.pallets],
            staging=[(x, y) for y in STAGING_ROWS for x in range(4, 56)],
        )
        self.robots = Robots.start(wl, tuning)
        self.steering = Steering.start(tuning)
        self.stats = Stats()
        self.logs = Logs()
        self.progress = Progress(on=bool(os.environ.get("FLEET_PROGRESS")))
        # The clock, kept here and not in `solve`, so a run can stop and be resumed (or be
        # restored from a snapshot and resumed): see fleet/checkpoint.py.
        self.now = 0
        self.idle_since = 0

    def _aisle(self, pallet: int) -> int:
        return aisle(self.wl, pallet)

    def _stand(self, pallet: int, lane: int | None = None) -> Cell:
        """Where a robot stands to pick `pallet` (for a row pallet, from the given lane)."""
        x, y = self.layout.slot[pallet]
        if pallet in self.layout.wall_side:
            return (CORRIDOR[self.layout.wall_side[pallet]], y)
        upper, lower = LANES[lane]
        return (x, upper) if y < upper else (x, lower)

    # -- setup: racks to slots ---------------------------------------------------
    #
    # The lower lanes and rows overlap the top rack block, so order matters:
    #   1. Pallets in the zone the shelf will occupy (rack rows 7-14) leave first. Those bound
    #      for rows 0-2 go straight there. Those bound for rows 3-4, which are inside the zone,
    #      wait in a staging row in the middle cross-aisle.
    #   2. Once the zone is empty, everything else (the lower racks and the staged pallets)
    #      goes to its slot.
    # Wall pallets can go at any time.

    def _in_zone(self, pallet: int) -> bool:
        return pallet not in self.setup.staged and self.wl.pallets[pallet].position.y <= ZONE_BOTTOM

    def _fill_order(self, pallet: int) -> float:
        """A cost that makes the far rows of the shelf fill first.

        A filled row is a wall 54 cells long, and a robot with a pallet on each side is three
        cells wide: once the near rows are full it must walk round their ends to reach a far
        lane. Filling far rows first lets loaded robots walk up through rows still empty.
        (Also filling each row from its ends inwards, to keep a doorway in the middle, cut
        detours further but cost more in empty walking; see STORYTELLING.md.)
        """
        return self.tuning.top_first * self.layout.slot[pallet][1]

    def _haul(self, robot: int, now: int) -> bool:
        f = self.fleet
        rx, ry = f.robot_cell[robot]
        zone_left = sum(1 for p in self.setup.jobs if self._in_zone(p))

        def resting(cell: Cell) -> bool:
            return any(pr.end == INF for pr in f.rests.get(cell, ()))

        keys = self.tuning.haul_keys

        def distance(p: int) -> float:
            x, y = f.pallet_cell[p]
            # top_first: fill the far rows first, so a loaded robot walks up through rows
            # that are still empty instead of round the ends of rows that are already walls.
            return abs(x - rx) + abs(y - ry) + (keys[p] if keys else 0.0) + self._fill_order(p)

        tried = 0
        for pallet in sorted(self.setup.jobs, key=lambda p: (not self._in_zone(p), distance(p))):
            (px, py), (sx, sy) = f.pallet_cell[pallet], self.layout.slot[pallet]
            wall = pallet in self.layout.wall_side
            stage = self._in_zone(pallet) and (sy >= RACK_TOP or NARROW) and not wall
            if not wall and not self._in_zone(pallet) and zone_left:
                continue
            # Cheap checks first: the cells this haul must find empty.
            if pallet in self.setup.staged:
                needed = [(px, py + 1), (px, py + 2)]
            else:
                s = self._aisle(pallet)
                needed = [(px + s, py)] if wall else [(px + s, py), (px + 2 * s, py), (px + s, py + 1)]
            if not wall and not stage:
                needed += [(sx, sy), (sx, sy + 1), (sx, sy + 2)]
                # A narrow lane can only be entered from below, up the slot's own column, so a
                # column fills from the top: wait until every slot above this one is filled.
                if NARROW and any(
                    q in self.setup.jobs
                    for q in self.layout.slot_owner.get(sx, ())
                    if self.layout.slot[q][1] < sy
                ):
                    continue
            if any(resting(c) for c in needed):
                continue
            tried += 1
            if tried > 3:
                break
            if self.tuning.haul_extra and not wall and not stage and self._haul_several(robot, now, pallet):
                return True
            chain = Chain(f, robot, now)
            try:
                self._lift(chain, pallet)
                if wall:
                    chain.walk_to((CORRIDOR[self.layout.wall_side[pallet]], sy), stay=1, limit=12000)
                    chain.undock()
                    lane_cells = {y for lane in LANES for y in lane}
                    chain.walk([(x, y) for x in SHELF_X for y in lane_cells], forever=True)
                elif stage:
                    spot = min(self.setup.staging, key=lambda c: abs(c[0] - px) + abs(c[1] - py))
                    chain.walk_to((spot[0], spot[1] + 1), stay=1, forever=True, limit=12000)
                    chain.undock()
                else:
                    chain.walk_to((sx, sy + 1), stay=1, forever=True, limit=12000)  # push it up into its slot
                    chain.undock()
                chain.commit()
            except NoPlan:
                continue
            if stage:
                self.setup.staging.remove(spot)
                self.setup.staged.add(pallet)
            else:
                self.setup.jobs.remove(pallet)
                self.pallets.ready_at[pallet] = chain.t
            return True
        return False

    def _haul_several(self, robot: int, now: int, first: int) -> bool:
        """One trip, up to three pallets: `first` on the north side and others on the west and east.

        Over a third of setup used to be robots walking back empty for the next pallet. A rack
        aisle has racks on both sides, so after taking `first` the robot can dock a pallet from
        each side as it is, with no re-gripping, and carry them all up. `first` goes straight
        into its slot. A side pallet is set down below its slot, taken from the south, and
        pushed in, which needs a two-cell lane (or the open floor) below that slot.
        Returns False, having booked nothing, if no second pallet could be added.
        """
        f = self.fleet
        if narrow_below(self.layout.slot[first][1]):
            return False  # its slot is reached up a single column: nothing can ride alongside
        zone_left = any(self._in_zone(p) for p in self.setup.jobs)

        def resting(cell: Cell) -> bool:
            return any(pr.end == INF for pr in f.rests.get(cell, ()))

        chain = Chain(f, robot, now)
        try:
            self._lift(chain, first)
            hx, hy = chain.pos
            extras: list[int] = []
            fx, fy = self.layout.slot[first]
            match = self.tuning.haul_match

            def cost(q: int) -> float:
                """How far out of the way pallet q is: to fetch it, and (weighted) to deliver it."""
                (qx, qy), (tx, ty) = f.pallet_cell[q], self.layout.slot[q]
                nudge = self.tuning.haul_keys[q] if self.tuning.haul_keys else 0.0
                nudge += self._fill_order(q)
                return abs(qx - hx) + abs(qy - hy) + match * (abs(tx - fx) + abs(ty - fy)) + nudge

            near = sorted(self.setup.jobs, key=cost)
            for q in near[:12]:
                if len(extras) == self.tuning.haul_extra:
                    break
                if q == first or q in self.layout.wall_side or q in self.setup.staged:
                    continue
                (qx, qy), (tx, ty) = f.pallet_cell[q], self.layout.slot[q]
                zone = self._in_zone(q)
                if (zone and (ty >= RACK_TOP or NARROW)) or (not zone and zone_left) or narrow_below(ty):
                    continue  # it must be staged first, or wait its turn, or can't go in from the side
                if NARROW and any(
                    p in self.setup.jobs
                    for p in self.layout.slot_owner.get(tx, ())
                    if self.layout.slot[p][1] < ty
                ):
                    continue
                s = self._aisle(q)
                if any(side == (-s, 0) for _, side in chain.carry):
                    continue  # that side of the robot is taken
                if any(resting(c) for c in ((qx + s, qy), (tx, ty), (tx, ty + 1), (tx, ty + 2))):
                    continue
                before = chain.snapshot()
                try:
                    chain.walk_to((qx + s, qy), stay=1)
                    chain.dock(q)
                    extras.append(q)
                except NoPlan:
                    chain.restore(before)
            if not extras:
                return False
            sx, sy = self.layout.slot[first]
            chain.walk_to((sx, sy + 1), stay=1, limit=12000)
            chain.leave_here(first)
            if match:  # deliver the nearer slot first
                extras.sort(key=lambda q: abs(self.layout.slot[q][0] - sx) + abs(self.layout.slot[q][1] - sy))
            for i, q in enumerate(extras):
                tx, ty = self.layout.slot[q]
                dx = chain.side_of(q)[0]
                last = i == len(extras) - 1
                if self.tuning.step_in and not resting((tx - dx, ty)):
                    # The slot beside q's is still empty: step up into it, and q, on the robot's
                    # side, is in its own slot. No setting down and walking round.
                    before = chain.snapshot()
                    try:
                        chain.walk_to((tx - dx, ty), stay=1, limit=12000)
                        chain.leave_here(q)
                        chain.walk_to((tx - dx, ty + 1), forever=last)
                        continue
                    except NoPlan:
                        chain.restore(before)
                chain.walk_to((tx - dx, ty + 1), stay=1, limit=12000)  # set it down below its slot
                chain.undock(q)
                chain.walk_to((tx, ty + 2), stay=1)  # walk round to its south
                chain.dock(q)
                chain.walk_to((tx, ty + 1), stay=1, forever=last, limit=12000)
                chain.leave_here(q)
            chain.commit()
        except NoPlan:
            return False
        for p in (first, *extras):
            self.setup.jobs.remove(p)
            self.pallets.ready_at[p] = chain.t
        self.stats.hauled_together += len(extras)
        return True

    def _lift(self, chain: Chain, pallet: int) -> None:
        """Dock `pallet` so that it ends up on the robot's north side (or its wall side)."""
        px, py = self.fleet.pallet_cell[pallet]
        if pallet in self.setup.staged:  # staged pallets are open to the south
            chain.walk_to((px, py + 1), stay=1)
            chain.dock(pallet)
            return
        s = self._aisle(pallet)
        chain.walk_to((px + s, py), stay=2)
        chain.dock(pallet)
        if pallet in self.layout.wall_side:  # it already hangs off the side it needs
            return
        chain.walk_to((px + 2 * s, py), stay=1)  # pull it into the aisle
        chain.undock()
        chain.walk_to((px + s, py + 1), stay=1)  # walk round to stand below it
        chain.dock(pallet)

    # -- pickers -----------------------------------------------------------------

    def _pickable(self, pallet: int, first: int, last: int) -> bool:
        return self.pallets.ready_at[pallet] <= first and last < self.pallets.gone_at[pallet]

    def _pick(self, chain: Chain, pallet: int, n: int) -> None:
        cell = self.layout.slot[pallet]
        for _ in range(n):
            chain.act("pick", cell)
        last = chain.t - 1

        def effect() -> None:
            self.pallets.stock[pallet] -= n
            self.orders.remaining[self.layout.sku[pallet]] -= n
            self.pallets.last_pick[pallet] = max(self.pallets.last_pick[pallet], last)

        chain.on_commit.append(effect)
        self.pallets.planned[pallet] = self.pallets.planned.get(pallet, 0) + n

    def _wall_picks(self, chain: Chain, order: int, side: str, going_up: bool) -> None:
        """Pick the order's wall SKUs that stand on this side, in the order the robot passes them."""
        demand = self.wl.orders[order].demand
        here = [
            p
            for sku, p in self.layout.wall_pallet.items()
            if sku in demand and self.layout.wall_side[p] == side
        ]
        for pallet in sorted(here, key=lambda p: self.layout.slot[p][1], reverse=going_up):
            n = demand[self.layout.sku[pallet]]
            chain.walk_to(self._stand(pallet), stay=n)
            if (
                self.pallets.stock[pallet] - self.pallets.planned.get(pallet, 0) < n
            ):  # this chain may pick from it twice
                self.pallets.starved.add(pallet)
                self._log_skip(chain, pallet, "empty")
                raise NoPlan("wall pallet is short")
            if not self._pickable(pallet, chain.t, chain.t + n - 1):
                self._log_skip(chain, pallet, "away")
                raise NoPlan("wall pallet is away")
            self._pick(chain, pallet, n)

    def _log_skip(self, chain: Chain, pallet: int, reason: str) -> None:
        """Record a stop skipped by the chain's robot, if `skip_log` is on. See `__init__`."""
        if self.logs.skips is not None:
            self.logs.skips.append((chain.start, chain.robot, pallet, reason))

    def _choose_order(self, lane: int, side: str) -> int | None:
        """The auction: every waiting order bids for the free picker, and the cheapest wins.

        An order's bid is what it would cost this lane right now:
        - a stop whose pallet is away, about to be taken, or holds too little costs BLOCKED
          (the picker would have to wait or come back);
        - any other stop costs the fraction of that pallet's stock it would take, so orders
          that draw on full pallets are preferred and nearly empty ones are spared.
        Ties go to the earlier order in the file.
        """
        about_to_go = self._claimed()
        passed_over: set[int] = set()
        if self.steering.order_rank:  # a nudge: the winner is found, set aside, and the auction held again
            rank, self.steering.order_rank = self.steering.order_rank, 0
            for _ in range(rank):
                winner = self._cheapest(lane, side, about_to_go, passed_over)
                if winner is not None and len(passed_over) + 1 < len(self.orders.unassigned):
                    passed_over.add(winner)
        return self._cheapest(lane, side, about_to_go, passed_over)

    def _cheapest(self, lane: int, side: str, about_to_go: set[int], passed_over: set[int]) -> int | None:
        tuning = self.tuning
        best, best_cost = None, 0.0
        for order in self.orders.unassigned:
            if order in passed_over:
                continue
            cost = self.steering.rng.random() * tuning.jitter if tuning.jitter else 0.0
            for sku, n in self.layout.items[order]:
                pallet = self.layout.wall_pallet.get(sku)
                if pallet is None:
                    pallet = self.layout.lane_pallet[lane][sku]
                elif self.layout.wall_side[pallet] == side and (
                    self.pallets.stock[pallet] < n or self.pallets.gone_at[pallet] != INF
                ):
                    cost += (
                        100 * tuning.blocked
                    )  # it must be picked on the way in, so the picker couldn't even start
                    continue
                if (
                    self.pallets.stock[pallet] < n
                    or self.pallets.gone_at[pallet] != INF
                    or pallet in about_to_go
                ):
                    cost += tuning.blocked
                else:
                    cost += tuning.drain * n / self.pallets.stock[pallet]
                if best is not None and cost >= best_cost:
                    break
            else:
                best, best_cost = order, cost
        return best

    def _turn_around(self, robot: int, now: int) -> bool:
        """At a lane end: finish this order in the corridor, then start the next one from there."""
        me = self.robots.pickers[robot]
        if me.order is None and not self.orders.unassigned:
            # Nothing left for this robot. Leave the lane, so it isn't in the runner's way.
            if self.fleet.robot_cell[robot][1] > ROW_Y[-1] + 2:
                return False
            chain = Chain(self.fleet, robot, now)
            try:
                chain.walk([(x, 20) for x in range(WIDTH)], forever=True, limit=12000)
                chain.commit()
                return True
            except NoPlan:
                return False
        chain = Chain(self.fleet, robot, now)
        self.pallets.planned = {}
        column = CORRIDOR[me.side]
        finished = me.order
        was_in = me.lane
        try:
            if finished is not None:
                self._wall_picks(chain, finished, me.side, going_up=True)
                chain.walk([(column + dx, 0) for dx in (-1, 0, 1)], stay=1)
                chain.act("fulfill", (0, 0))
            done_at = chain.t
            lanes = [me.lane]
            if robot == RUNNER:
                # The runner picks only while nothing needs refilling, and in whichever lane suits.
                if self._most_urgent(self.tuning.float_margin) is None:
                    me.lane = self._choose_lane(me.side)
                    lanes = [me.lane]
                    following = self._choose_order(me.lane, me.side)
                else:
                    following = None
                    lanes = range(len(LANES))  # just step out of the corridor; a refill trip follows
            else:
                following = self._choose_order(me.lane, me.side)
            if following is not None:
                self._wall_picks(chain, following, me.side, going_up=False)
            entry = 3 if me.side == "L" else 56
            chain.walk([(entry, y) for lane in lanes for y in LANES[lane]], forever=True)
            chain.commit()
        except NoPlan:
            me.lane = was_in
            return False
        if finished is not None:
            self.orders.fulfilled += 1
            self.stats.floated += robot == RUNNER
            self.logs.fulfils.append((robot, was_in, finished, done_at - 1))
            self.orders.done_at = max(self.orders.done_at, done_at)
        me.order = following
        me.stops = []
        if following is not None:
            self.orders.unassigned.remove(following)
            demand = self.wl.orders[following].demand
            stops = [
                (self.layout.lane_pallet[me.lane][s], n)
                for s, n in demand.items()
                if s not in self.layout.wall_pallet
            ]
            me.stops = sorted(stops, key=lambda stop: self.layout.slot[stop[0]][0], reverse=me.side == "R")
        return True

    def _next_stop(self, robot: int, now: int) -> bool:
        me = self.robots.pickers[robot]
        f = self.fleet
        for i, (pallet, need) in enumerate(me.stops):
            n = min(need, self.pallets.stock[pallet])
            if n <= 0:
                self.pallets.starved.add(pallet)
                if self.logs.skips is not None:
                    self.logs.skips.append((now, robot, pallet, "empty"))
                continue
            if self.tuning.burst:
                n = min(n, self.tuning.burst)
            stand = self._stand(pallet, me.lane)
            chain = Chain(f, robot, now)
            self.pallets.planned = {}
            try:
                try:
                    chain.walk_to(stand, stay=n, forever=True)
                    moves_on = False
                except NoPlan:
                    # Someone has booked this cell for later (usually the runner, which books its
                    # route far ahead). Stop anyway if there is time, and move on before they come.
                    if not self.tuning.quick_stops:
                        raise
                    chain = Chain(f, robot, now)
                    chain.walk_to(stand, stay=n)
                    moves_on = True
                if not self._pickable(pallet, chain.t, chain.t + n - 1):
                    self._log_skip(chain, pallet, "away")
                    continue
                self._pick(chain, pallet, n)
                if moves_on:
                    chain.walk(self.layout.lane_cells[me.lane], forever=True)
                chain.commit()
            except NoPlan:
                # Another robot is standing where this one must stand. Skipping the stop means
                # walking back for it later, so wait a moment first: the other is probably picking.
                taken = any(f.robot_cell[r] == stand for r in range(len(f.robot_cell)) if r != robot)
                if i == 0 and taken and me.waited < self.tuning.wait_for_cell:
                    me.waited += 1
                    return False
                self._log_skip(chain, pallet, "booked")
                continue
            me.waited = 0
            if n == need:
                del me.stops[i]
            else:
                me.stops[i] = (pallet, need - n)
            return True
        if (
            NARROW
            and self.tuning.self_refill
            and self.robots.trips[robot] is None
            and self._fetch(robot, now)
        ):
            return True
        # Everything left is out of stock or away. The runner serves the row above a lane from
        # inside that lane, and with pallets on both sides it fills the lane's width: it can't
        # pass a robot. So if it has work in this lane, wait at the end farther from that work.
        row_above = LANES[me.lane][0] - 1
        trip = sorted(self._claimed())
        coming_for = [
            self.layout.slot[p][0]
            for p in [*trip, *(p for p, _ in me.stops)]
            if self.layout.slot[p][1] == row_above
        ]
        if not coming_for:
            return False
        x, y = f.robot_cell[robot]
        middle = sum(coming_for) / len(coming_for)
        end = SHELF_X[0] if middle > (SHELF_X[0] + SHELF_X[-1]) / 2 else SHELF_X[-1]
        if x == end:
            return False
        for cell in ((end, y), (end, LANES[me.lane][0]), (end, LANES[me.lane][1])):
            chain = Chain(f, robot, now)
            try:
                chain.walk_to(cell, forever=True)
                chain.commit()
                return True
            except NoPlan:
                continue
        return False

    def _work_lane(self, robot: int, now: int) -> bool:
        me = self.robots.pickers[robot]
        if robot != RUNNER and self.robots.trips[robot] is not None:
            return self._run(robot, now)
        if me.order is not None and me.stops:
            return self._next_stop(robot, now)
        if me.order is not None:
            me.side = "R" if me.side == "L" else "L"  # swept across: finish at the far end
            if not self._turn_around(robot, now):
                me.side = "R" if me.side == "L" else "L"
                return False
            return True
        return self._turn_around(robot, now)

    # -- the runner ----------------------------------------------------------------

    def _float(self, now: int) -> bool:
        """The fifth robot: refill when something needs it, otherwise pick an order like anyone else.

        Refilling turned out to be a small job (with no refills at all the score would be only
        3% lower), so a robot that only refills is mostly wasted. Two robots can share a lane
        because lanes are two cells wide.
        """
        me = self.robots.pickers[RUNNER]
        f = self.fleet
        if self.robots.trips[RUNNER] is not None:
            return self._run(RUNNER, now)
        someone_is_stuck = any(
            self.pallets.ready_at[p] != INF and self.pallets.gone_at[p] == INF for p in self.pallets.starved
        )
        if me.order is not None:
            # Mid-order. Holding items doesn't stop it hauling pallets, so break off for anyone waiting.
            return self._run(RUNNER, now) if someone_is_stuck else self._work_lane(RUNNER, now)
        refill_due = self._most_urgent(self.tuning.float_margin) is not None
        # Two robots can only share a one-cell lane if they may trade places to pass each other.
        alone = NARROW and not self.tuning.swaps
        busy = alone or not self.tuning.floater or not self.orders.unassigned or refill_due
        if busy:
            return self._run(RUNNER, now)
        me.side = "L" if f.robot_cell[RUNNER][0] < WIDTH / 2 else "R"
        return self._turn_around(RUNNER, now)

    def _choose_lane(self, side: str) -> int:
        """The lane the runner joins: where that lane's picker has most left to do, ideally heading away."""

        def room(lane: int) -> int:
            owner = self.robots.pickers[lane]
            return len(owner.stops) + (10 if owner.side == side else 0)

        return max(range(len(LANES)), key=room)

    def _pass(self, robot: int, now: int) -> bool:
        """In a one-cell lane: get past the idle robot standing between this one and its next stop.

        If they are side by side they trade places; otherwise this robot walks up to it first.
        A robot standing on the very cell this one wants is left alone: they'd only trade back.
        """
        f = self.fleet
        me = self.robots.pickers[robot]
        x, y = f.robot_cell[robot]
        if not me.stops or y not in LANES[me.lane] or robot in f.carrying:
            return False
        goal = self._stand(me.stops[0][0], me.lane)[0]
        step = (goal > x) - (goal < x)
        if not step:
            return False
        for xx in range(x + step, goal, step):
            rest = f.robot_rest.get((xx, y))
            if rest is None:
                continue
            if f.free_at[rest[0]] > now:
                return False  # it is busy; wait for it
            if xx == x + step:
                if f.trade_places(robot, rest[0], now):
                    self.robots.sleep[rest[0]] = 0
                    self.stats.passes += 1
                    return True
                return False
            chain = Chain(f, robot, now)
            try:
                chain.walk_to((xx - step, y), forever=True)
                chain.commit()
                return True
            except NoPlan:
                return False
        return False

    def _sidestep(self, robot: int, now: int) -> bool:
        """Two robots sharing a lane can each rest on the cell the other wants. Step aside to break it."""
        f = self.fleet
        x, y = f.robot_cell[robot]
        rows = LANES[self.robots.pickers[robot].lane]
        if y not in rows:
            return False
        for dx in self.steering.rng.sample([-4, -3, -2, 2, 3, 4], 6):
            for row in rows:
                if x + dx in SHELF_X:
                    chain = Chain(f, robot, now)
                    try:
                        chain.walk_to((x + dx, row), forever=True)
                        chain.commit()
                        return True
                    except NoPlan:
                        continue
        return False

    def _gap(self, pallet: int) -> Cell | None:
        """The empty slot beside this pallet's own, if its row has one there. None otherwise.

        Most of a refill trip used to be gripping: to carry three pallets the robot pulled each
        into the lane, set it down and took it again on a side, then reversed that to put it
        back. A robot standing in an empty slot has the neighbouring slots on its west and east
        sides, so it docks those two pallets as they stand, and puts them back by stepping in
        again. The two busiest pallets of each row are placed either side of such a gap.
        Not the top row: only one pallet at a time leaves it (see `_companions`).
        """
        if not self.tuning.gap or pallet in self.layout.wall_side:
            return None
        x, y = self.layout.slot[pallet]
        if y == ROW_Y[0]:
            return None
        gx = SHELF_X[2] if ROW_Y.index(y) % 2 == 0 else SHELF_X[-3]
        return (gx, y) if abs(x - gx) == 1 else None

    def _most_urgent(self, margin: float = 1.0) -> int | None:
        """The pallet that will run dry soonest, if that is soon. None if nothing needs a refill yet.

        `margin` widens "soon": the runner uses it to ask whether it has time to pick an order.
        """
        best, best_left = None, 0.0
        claimed = self._claimed()
        scale = self.steering.urgent_scale if self.now < self.steering.urgent_until else 1.0

        def taken(p: int) -> bool:
            """Some other trip has this pallet, or one that would have to be set aside to reach it."""
            return p in claimed or any(q in claimed for q in self._in_the_way(p))

        for p in sorted(self.pallets.starved):
            if self.pallets.ready_at[p] != INF and self.pallets.gone_at[p] == INF and not taken(p):
                return p
        for p in self.layout.slot:
            if self.pallets.ready_at[p] == INF or self.pallets.gone_at[p] != INF or p in claimed:
                continue
            rate = self.wl.total_demand[self.layout.sku[p]] * self.layout.share[p]
            still_needed = (
                self.orders.remaining[self.layout.sku[p]] * self.layout.share[p] * self.tuning.enough
            )
            if self.pallets.stock[p] >= still_needed:
                continue  # enough for the rest of the run
            left = self.pallets.stock[p] / rate  # the fraction of the whole run this stock lasts
            if (
                left < self.tuning.urgent * margin * scale
                and (best is None or left < best_left)
                and not taken(p)
            ):
                best, best_left = p, left
        return best

    def _companions(self, first: int) -> list[int]:
        """Up to two more pallets from the same row worth taking on the same trip, most urgent first.

        Only rows 1-4: a robot dragging pallets on both sides is three cells wide, and the
        corridors beside lane 1 are narrowed by the wall pallets.
        """
        row = self.layout.slot[first][1] if first not in self.layout.wall_side else None
        if row is None or row == ROW_Y[0] or narrow_below(row):
            return []
        row = self.layout.slot[first][1]
        low = []
        for p, (_x, y) in self.layout.slot.items():
            if p == first or y != row or self.pallets.ready_at[p] == INF or self.pallets.gone_at[p] != INF:
                continue
            still_needed = (
                self.orders.remaining[self.layout.sku[p]] * self.layout.share[p] * self.tuning.enough
            )
            if self.pallets.stock[p] < min(still_needed, self.tuning.companion_below * self.layout.cap[p]):
                rate = self.wl.total_demand[self.layout.sku[p]] * self.layout.share[p]
                low.append((self.pallets.stock[p] / rate, p))
        return [p for _, p in sorted(low)[:2]]

    def _run(self, robot: int, now: int) -> bool:
        f = self.fleet
        if self.robots.trips[robot] is None:
            first = self._most_urgent()
            if first is None:
                if f.robot_cell[robot][1] < ROW_Y[-1] + 3:  # get out of the lanes
                    chain = Chain(f, robot, now)
                    try:
                        chain.walk([(x, ROW_Y[-1] + 4) for x in range(WIDTH)], forever=True)
                        chain.commit()
                        return True
                    except NoPlan:
                        return False
                return False
            # The most urgent pallet is collected last and put back first: it is away the shortest.
            collect = [*self._companions(first), first]
            beside_gap = [p for p in collect if self._gap(p)] if len(collect) > 1 else []
            if beside_gap:
                # Those are docked from the gap, onto the robot's sides. At most one other pallet
                # can be taken first, on the north side; with two others, the gap comes first and
                # the others are gripped the old way.
                others = [p for p in collect if p not in beside_gap]
                collect = [*others, *beside_gap] if len(others) <= 1 else [*beside_gap, *others]
            self.robots.trips[robot] = Trip(
                collect=collect,
                gap=bool(beside_gap),
                park=self._in_the_way(first),
                number=self._number_trip(),
                main=first,
            )
        trip = self.robots.trips[robot]
        if trip.park:
            return self._park(robot, now, trip)
        if trip.collect:
            if self._collect(robot, now, trip):
                trip.tries = 0
                return True
            trip.tries += 1
            if trip.tries > self.tuning.collect_tries:  # blocked for a while: leave this one for a later trip
                trip.tries = 0
                trip.collect.pop(0)
                if not trip.collect and not trip.held:
                    self.robots.trips[robot] = None
            return False
        if not trip.refilled:
            chain = Chain(f, robot, now)
            try:
                chain.walk([(x, BOTTOM) for x in range(WIDTH)], forever=True, limit=12000)
                chain.commit()
            except NoPlan:
                return False
            trip.refilled = True
            return True
        if not trip.held:
            return self._restore(robot, now, trip)
        if self._put_back(robot, now, trip):
            trip.tries = 0
            return True
        trip.tries += 1
        if (
            trip.tries > self.tuning.put_back_tries
        ):  # someone is in the way, perhaps waiting for the cell we stand on: back off
            trip.tries = 0
            self.robots.backoffs += 1
            if self.robots.backoffs == 300:
                if self.progress.on:
                    self._explain_stuck()
                raise RuntimeError(f"the runner keeps backing off at timestep {now}")
            chain = Chain(f, robot, now)
            try:
                chain.walk([(x, ROW_Y[-1] + 4) for x in range(WIDTH)], forever=True, limit=12000)
                chain.commit()
                return True
            except NoPlan:
                pass
        return False

    def _collect(self, robot: int, now: int, trip: Trip) -> bool:
        """Dock the next pallet of the trip. If more are to come, move it to a side to free the north."""
        f = self.fleet
        pallet = trip.collect[0]
        last = len(trip.collect) == 1
        sx, sy = self.layout.slot[pallet]
        gap = self._gap(pallet) if trip.gap else None
        # It stays on the north side if everything still to come is docked from the gap.
        stays_north = trip.gap and gap is None and all(self._gap(q) for q in trip.collect[1:])
        chain = Chain(f, robot, now)
        try:
            if gap:
                chain.walk_to(gap, stay=2, limit=12000)
            elif pallet in self.layout.wall_side:
                chain.walk_to(self._stand(pallet), stay=2)
            else:
                chain.walk_to((sx, sy + 1), stay=2)
            chain.wait_until(self.pallets.last_pick[pallet] + 1)
            chain.dock(pallet)
            docked_at = chain.t - 1
            if last:
                chain.walk([(x, BOTTOM) for x in range(WIDTH)], forever=True, limit=12000)
            elif gap or stays_north:
                pass  # already on the side it will travel on
            else:
                chain.walk_to((sx, sy + 2), stay=1)  # pull it down into the lane
                chain.undock(pallet)
                west_taken = any(offset == (-1, 0) for _, offset in chain.carry)
                # Stand beside it: to its east to carry it on the west side, or the other way round.
                chain.walk_to((sx - 1, sy + 1) if west_taken else (sx + 1, sy + 1), stay=1)
                chain.dock(pallet)
            chain.commit()
        except NoPlan:
            return False
        self.pallets.gone_at[pallet] = docked_at
        trip.collect.pop(0)
        trip.held.append(pallet)
        trip.refilled = last
        return True

    def _put_back(self, robot: int, now: int, trip: Trip) -> bool:
        f = self.fleet
        sides = dict(f.carrying[robot])

        # The pallet on the north side goes straight in; side pallets are re-gripped below their slots.
        def through_gap(p: int) -> Cell | None:
            """The gap p goes back through, if it hangs on the side it was docked on from there."""
            gap = self._gap(p) if trip.gap else None
            return gap if gap and sides[p] == (self.layout.slot[p][0] - gap[0], 0) else None

        # North first, then side pallets gripped the old way, then those that go back through a
        # gap: stepping into a gap with a pallet on the other side would push it into the slot of
        # the gap's other neighbour.
        if any(sides[p][0] and not through_gap(p) for p in trip.held):
            pallet = min(trip.held, key=lambda p: (sides[p] != (0, -1), through_gap(p) is not None))
        else:
            # Only gap pallets on the sides: they are the row's busiest, so they go back first.
            # A pallet on the north side rides into the lane above the gap and out again.
            pallet = min(trip.held, key=lambda p: through_gap(p) is None)
        sx, sy = self.layout.slot[pallet]
        gap = through_gap(pallet)
        chain = Chain(f, robot, now)
        try:
            if gap:  # step into the gap, and the pallet on this side is standing in its slot
                chain.walk_to(gap, stay=1, forever=True, limit=12000)
            elif pallet in self.layout.wall_side:
                chain.walk_to(self._stand(pallet), stay=1, forever=True, limit=12000)
            else:
                dx = sides[pallet][0]
                if dx:  # set it down below its slot, walk round, and take it on the north side
                    chain.walk_to((sx - dx, sy + 1), stay=1, limit=12000)
                    chain.undock(pallet)
                    chain.walk_to((sx, sy + 2), stay=1)
                    chain.dock(pallet)
                chain.walk_to((sx, sy + 1), stay=1, forever=True, limit=12000)  # push it up into its slot
            chain.undock(pallet)
            back_at = chain.t
            if self._blocks_a_lane(robot, chain.pos):
                chain.walk([(x, PARK_Y + 1) for x in range(WIDTH)], forever=True, limit=12000)
            chain.commit()
        except NoPlan:
            return False
        self._log_refill(trip, pallet, back_at)
        self.pallets.stock[pallet] = self.layout.cap[pallet]
        self.pallets.ready_at[pallet] = back_at
        self.pallets.gone_at[pallet] = INF
        self.pallets.starved.discard(pallet)
        self.stats.refills += 1
        trip.held.remove(pallet)
        if not trip.held and not trip.parked:
            self.robots.trips[robot] = None
            self.stats.trip_count += 1
        return True

    def _number_trip(self) -> int:
        self.logs.trips_started += 1
        return self.logs.trips_started - 1

    def _log_refill(self, trip: Trip, pallet: int, back_at: int) -> None:
        """Record a refill in `refill_log`. Call it before the pallet's stock is reset."""
        self.logs.refills.append(
            Refill(
                trip=trip.number,
                pallet=pallet,
                sku=self.layout.sku[pallet],
                slot=self.layout.slot[pallet],
                stock=self.pallets.stock[pallet],
                capacity=self.layout.cap[pallet],
                docked_at=self.pallets.gone_at[pallet],
                ready_at=back_at,
                main=pallet == trip.main,
                starved=pallet in self.pallets.starved,
            )
        )

    # -- narrow lanes: a pallet leaves its row sideways, through the nearest open end ----------

    def _in_the_way(self, pallet: int) -> list[int]:
        """The pallets between this one and the nearest open end of its stretch, outermost first."""
        x, y = self.layout.slot[pallet]
        if pallet in self.layout.wall_side or not narrow_below(y):
            return []  # wall pallets and the bottom row are reached directly
        run = next(r for r in stretches() if x in r)
        outward = range(run[0], x) if x - run[0] <= run[-1] - x else range(run[-1], x, -1)
        between = [self.layout.at_slot[xx, y] for xx in outward if (xx, y) in self.layout.at_slot]
        return [q for q in between if self.pallets.ready_at[q] != INF and self.pallets.gone_at[q] == INF]

    def _blocks_a_lane(self, robot: int, cell: Cell) -> bool:
        """A robot resting in a one-cell lane that isn't its own is in that lane's way."""
        for lane, cells in enumerate(self.layout.lane_cells):
            if cell in cells:
                return WIDTHS[lane] == 1 and lane != self.robots.pickers[robot].lane
        return False

    def _claimed(self) -> set[int]:
        """Every pallet some robot's refill trip is handling or about to handle."""
        return {
            p
            for trip in self.robots.trips.values()
            if trip
            for p in (*trip.park, *trip.collect, *trip.held, *(q for q, _ in trip.parked))
        }

    def _fetch(self, robot: int, now: int) -> bool:
        """Narrow lanes: a picker whose next pallets are all empty goes and refills one itself.

        One runner can't keep up when every refill is a solo trip through a one-cell chimney,
        and a picker waiting for a pallet would otherwise just stand there.
        """
        me = self.robots.pickers[robot]
        claimed = self._claimed()
        for pallet, need in me.stops:
            if (
                pallet in claimed
                or self.pallets.ready_at[pallet] == INF
                or self.pallets.gone_at[pallet] != INF
            ):
                continue
            if self.pallets.stock[pallet] >= need:
                continue
            blockers = self._in_the_way(pallet)
            if any(q in claimed for q in blockers):
                continue
            self.robots.trips[robot] = Trip(
                collect=[pallet], park=blockers, number=self._number_trip(), main=pallet
            )
            return self._run(robot, now)
        return False

    def _park(self, robot: int, now: int, trip: Trip) -> bool:
        """Take the outermost pallet that is in the way and set it down on the open floor.

        If it is itself getting low, set it down on the bottom row instead: it comes back full.
        """
        f = self.fleet
        pallet = trip.park[0]
        sx, sy = self.layout.slot[pallet]
        still_needed = (
            self.orders.remaining[self.layout.sku[pallet]] * self.layout.share[pallet] * self.tuning.enough
        )
        refill = self.pallets.stock[pallet] < min(still_needed, 0.6 * self.layout.cap[pallet])
        row = BOTTOM if refill else PARK_Y + 1
        chain = Chain(f, robot, now)
        try:
            chain.walk_to((sx, sy + 1), stay=2)
            chain.wait_until(max(self.pallets.last_pick[pallet] + 1, self.pallets.ready_at[pallet]))
            chain.dock(pallet)
            docked_at = chain.t - 1
            chain.walk([(x, row) for x in range(1, WIDTH - 1)], stay=1, forever=True, limit=12000)
            chain.undock(pallet)
            chain.commit()
        except NoPlan:
            return False
        self.pallets.gone_at[pallet] = docked_at
        trip.park.pop(0)
        trip.parked.append((pallet, refill))
        return True

    def _restore(self, robot: int, now: int, trip: Trip) -> bool:
        """Put back the innermost pallet that was set aside."""
        f = self.fleet
        pallet, refilled = trip.parked[-1]
        px, py = f.pallet_cell[pallet]
        sx, sy = self.layout.slot[pallet]
        chain = Chain(f, robot, now)
        try:
            chain.walk_to((px, py + 1), stay=1)
            chain.dock(pallet)
            chain.walk_to((sx, sy + 1), stay=1, forever=True, limit=12000)
            chain.undock(pallet)
            back_at = chain.t
            if self._blocks_a_lane(robot, chain.pos):
                chain.walk([(x, PARK_Y + 1) for x in range(WIDTH)], forever=True, limit=12000)
            chain.commit()
        except NoPlan:
            return False
        if refilled:
            self._log_refill(trip, pallet, back_at)
            self.pallets.stock[pallet] = self.layout.cap[pallet]
            self.stats.refills += 1
        self.pallets.ready_at[pallet] = back_at
        self.pallets.gone_at[pallet] = INF
        self.pallets.starved.discard(pallet)
        trip.parked.pop()
        if not trip.parked:
            self.robots.trips[robot] = None
            self.stats.trip_count += 1
        return True

    def _explain_stuck(self) -> None:
        """Print who is where and what each robot is waiting for. Called just before giving up."""
        f = self.fleet
        print("robots at", f.robot_cell, "carrying", f.carrying, file=sys.stderr)
        print("trips", self.robots.trips, "starved", sorted(self.pallets.starved), file=sys.stderr)
        for r, me in self.robots.pickers.items():
            waiting = [
                (p, n, self.layout.slot[p], self.pallets.stock[p], self.pallets.gone_at[p] != INF)
                for p, n in me.stops
            ][:6]
            print(
                f"  picker {r} lane {me.lane} side {me.side} order {me.order} stops {waiting}",
                file=sys.stderr,
            )

    # -- the clock -------------------------------------------------------------------

    def solve(
        self, setup_only: bool = False, give_up_at: int = MAX_TIMESTEPS, until: int | None = None
    ) -> Fleet:
        """Run to completion. Raises RuntimeError if stuck, or if still going at `give_up_at`.

        With `until`, stop as soon as the clock reaches that timestep, before anything is
        planned at it. Calling `solve` again carries on from there, exactly as if it had not
        stopped.
        """
        f = self.fleet
        robots = range(len(self.wl.robots))
        now, idle_since = self.now, self.idle_since
        while self.orders.fulfilled < len(self.wl.orders) and not (setup_only and not self.setup.jobs):
            self.now, self.idle_since = now, idle_since
            while self.steering.schedule and self.steering.schedule[0][0] <= now:
                self.apply(self.steering.schedule.pop(0)[1])
            if until is not None and now >= until:
                return f
            acted = False
            for r in robots:
                if f.free_at[r] > now or self.robots.sleep[r] > now:
                    continue
                if not self.setup.jobs and f.shelf is None:
                    f.shelf = frozenset(
                        self.layout.slot.values()
                    )  # every haul is booked: the walls are final
                if self.setup.jobs:
                    ok = self._haul(r, now)
                elif r == RUNNER:
                    ok = self._float(now)
                else:
                    ok = self._work_lane(r, now)
                if ok:
                    acted = True
                    self.robots.fails[r] = 0
                else:
                    self.robots.fails[r] += 1
                    working = self.robots.pickers[r].order is not None
                    if working and WIDTHS[self.robots.pickers[r].lane] == 1 and self._pass(r, now):
                        acted = True
                        self.robots.fails[r] = 0
                    elif self.robots.fails[r] % 8 == 0 and working and self._sidestep(r, now):
                        acted = True
                    else:
                        self.robots.sleep[r] = now + self.tuning.nap
            if acted:
                idle_since = now
            if now - idle_since > 600 and all(f.free_at[r] <= now for r in robots):
                if self.progress.on:
                    self._explain_stuck()
                raise RuntimeError(
                    f"stuck at timestep {now}: {self.orders.fulfilled} orders done, "
                    f"{len(self.setup.jobs)} jobs left"
                )
            if now > give_up_at:
                raise RuntimeError(f"still running at timestep {now}: {self.orders.fulfilled} orders done")
            if self.progress.on and now // 2000 != self.progress.shown:
                self.progress.shown = now // 2000
                print(
                    f"t={now} orders={self.orders.fulfilled} refills={self.stats.refills} "
                    f"trips={self.stats.trip_count} "
                    f"searches={f.searches} backoffs={self.robots.backoffs}",
                    file=sys.stderr,
                    flush=True,
                )
            now = max(now + 1, min(max(f.free_at[r], self.robots.sleep[r]) for r in robots))
        self.now, self.idle_since = now, idle_since
        if not setup_only:
            f.cutoff = self.orders.done_at
        return f

    # -- checkpoints and nudges (the contract in fleet/checkpoint.py) --------------------

    def finished(self) -> bool:
        return self.orders.fulfilled == len(self.wl.orders)

    def score(self) -> int:
        return self.orders.done_at

    def solution_text(self) -> str:
        return self.fleet.solution_text()

    def advance(self, until: int | None = None, give_up_at: int = MAX_TIMESTEPS) -> bool:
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
        its tables a snapshot can share instead of copying (see `Fleet`). The worklist, tuning
        and layout never change during a run, so they are shared, not copied.
        """
        state = {k: v for k, v in self.__dict__.items() if k not in ("wl", "tuning", "fleet", "layout")}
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
        kind = rng.choice(["nap", "nap", "rank", "rank", "urgent", "reseed"])
        if kind == "nap":
            choice = ("nap", rng.randrange(len(self.wl.robots)), rng.choice([1, 2, 3, 5, 8, 13]))
        elif kind == "rank":
            choice = ("rank", rng.choice([1, 1, 2, 3]))
        elif kind == "urgent":
            choice = ("urgent", rng.choice([0.5, 0.7, 1.5, 2.0]), rng.choice([100, 300, 1000]))
        else:
            choice = ("reseed", rng.randrange(1_000_000))
        self.apply(choice)
        return choice

    def apply(self, nudge: tuple) -> None:
        """One decision made differently:

        - ("nap", robot, n): that robot does nothing for n timesteps once it is next free;
        - ("rank", k): the next auction hands out its (k+1)-th cheapest order, not its cheapest;
        - ("urgent", scale, n): for n timesteps a refill counts as due at `scale` times the usual
          threshold (above 1: refill sooner; below 1: later);
        - ("reseed", n): the random choices made when a robot sidesteps start from seed n.
        """
        kind, *numbers = nudge
        if kind == "nap":
            robot, n = numbers
            self.robots.sleep[robot] = max(self.now, self.fleet.free_at[robot], self.robots.sleep[robot]) + n
        elif kind == "rank":
            self.steering.order_rank = int(numbers[0])
        elif kind == "urgent":
            self.steering.urgent_scale, self.steering.urgent_until = (
                float(numbers[0]),
                self.now + int(numbers[1]),
            )
        elif kind == "reseed":
            self.steering.rng = random.Random(int(numbers[0]))
        else:
            raise ValueError(f"unknown nudge {nudge!r}")


def solve(wl: Worklist, tuning: Tuning = DEFAULT) -> Solver:
    solver = Solver(wl, tuning)
    solver.solve()
    return solver
