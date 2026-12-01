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
at the end they finish at. Robot 4 is the runner: it pulls nearly empty pallets down out
of their row (lanes are two cells wide so that this is possible), up to three a trip,
carries them to the bottom row and puts them back. See "the runner" below.

Setup: all five robots empty the racks. Each pallet is pulled sideways into the aisle,
re-gripped from below (see docs/design/docking-geometry.md), and pushed up into its slot.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from itertools import permutations

from fleet.core import HEIGHT, INF, WIDTH, Cell, Chain, Fleet, NoPlan
from warehouse.model import Worklist

ROW_Y = (0, 3, 6, 9, 12)
LANES = ((1, 2), (4, 5), (7, 8), (10, 11))  # (upper cells, lower cells) of each lane
SHELF_X = range(3, 57)
CORRIDOR = {"L": 1, "R": 58}  # the column robots stand in to reach the wall pallets and to fulfill
WALL = {"L": [(0, 1), (0, 2), (0, 0)], "R": [(59, 0), (59, 1), (59, 2)]}
RUNNER = 4
BOTTOM = HEIGHT - 1
ZONE_BOTTOM = (
    14  # rack pallets at or above this row stand where the shelf (and the runner's room below it) will be
)
STAGING_Y = 18  # staged pallets wait here, each with a free cell to its south
WEST, EAST, NORTH = (-1, 0), (1, 0), (0, -1)  # sides of the robot a docked pallet can hang off
# The runner's trips. Stock is measured in how long it lasts, as a fraction of the whole run.
MAX_CARRY = 3  # pallets per trip: west, east and north (on row 39 the south side is off the grid)
URGENT = 0.006  # a trip starts once some pallet's stock lasts less than this
COMPANION = 0.03  # others join it if theirs lasts less than this,
NEAR = 8  # and they stand in the same row, at most this many columns away


@dataclass
class Picker:
    lane: int
    side: str = "L"  # the end of the lane it is at, or heading out from
    order: int | None = None
    stops: list[tuple[int, int]] = field(default_factory=list)  # (pallet, quantity) still to pick
    in_lane: bool = False


class Solver:
    def __init__(self, wl: Worklist) -> None:
        self.wl = wl
        self.fleet = Fleet(
            robot_cell=[tuple(r.position) for r in wl.robots],
            free_at=[0] * len(wl.robots),
            pallet_cell=[tuple(p.position) for p in wl.pallets],
        )
        self.sku = [p.sku for p in wl.pallets]
        self.cap = [wl.sku_capacities[p.sku] for p in wl.pallets]
        self.stock = list(self.cap)  # what's left after every committed pick
        self.ready_at = [INF] * len(wl.pallets)  # first timestep the pallet can be picked in its slot
        self.gone_at = [INF] * len(wl.pallets)  # the timestep the runner docks it (no picks from then)
        self.last_pick = [-1] * len(wl.pallets)  # latest committed pick
        self.share = [0.0] * len(wl.pallets)  # the fraction of its SKU's demand this pallet serves
        self.slot: dict[int, Cell] = {}
        self.wall_side: dict[int, str] = {}  # wall pallets: which corridor they stand beside
        self.jobs: list[int] = []  # pallets still to be brought to their slots
        self.remaining = Counter(wl.total_demand)  # demand not yet committed as picks
        self.next_order = 0
        self.fulfilled = 0
        self.done_at = 0
        self.pickers = {r: Picker(lane=r) for r in range(4)}
        self.refilling: list[int] = []  # pallets the runner has taken and not yet put back
        self.staged: set[int] = set()
        self.staging = list(range(4, 56))  # free columns in the staging row
        self.starved: set[int] = set()  # pallets a picker found short: the runner takes these first
        self.planned: dict[int, int] = {}  # picks added to the chain being built, not yet committed
        self.sleep = [0] * len(wl.robots)
        self.refills = 0
        self.trips = 0
        self._lay_out()

    # -- layout ----------------------------------------------------------------

    def _lay_out(self) -> None:
        wl = self.wl
        copies = {sku: len(ps) for sku, ps in wl.pallets_by_sku.items()}
        rows_for = {3: (0, 2, 4), 2: (1, 3)}
        # Popular SKUs go in the middle of a row: every sweep passes the middle.
        centre_out = sorted(SHELF_X, key=lambda x: abs(x - (WIDTH - 1) / 2))
        column: dict[int, int] = {}
        for n in (3, 2):
            skus = sorted((s for s in copies if copies[s] == n), key=lambda s: -wl.total_demand[s])
            assert len(skus) <= len(centre_out), "a pallet row can't hold this many SKUs"
            column.update(zip(skus, centre_out, strict=False))
        # Pallets standing where the shelf will be are assigned first, so they get the top rows
        # where possible: those can be filled before the zone is cleared.
        taken: Counter[int] = Counter()
        walls = {"L": list(WALL["L"]), "R": list(WALL["R"])}
        for p in sorted(wl.pallets, key=lambda p: (p.position.y > ZONE_BOTTOM, p.position.y)):
            n = copies[p.sku]
            if n == 1:
                # A rack pallet is docked from its aisle. If the aisle is to its east it hangs off
                # the robot's west side, which is how it must sit against the left wall.
                side = "L" if self._aisle(p.id) == 1 else "R"
                self.slot[p.id] = walls[side].pop(0)
                self.wall_side[p.id] = side
                self.share[p.id] = 1.0
            else:
                row = rows_for[n][taken[p.sku]]
                taken[p.sku] += 1
                self.slot[p.id] = (column[p.sku], ROW_Y[row])
                self.share[p.id] = 0.5 if row in (1, 2, 3) else 0.25
        self.jobs = [p.id for p in wl.pallets]
        # lane -> SKU -> the pallet that lane picks it from
        self.lane_pallet: list[dict[int, int]] = [{} for _ in LANES]
        for p, (_x, y) in self.slot.items():
            if p in self.wall_side:
                continue
            row = ROW_Y.index(y)
            for lane in (row - 1, row):
                if 0 <= lane < len(LANES):
                    self.lane_pallet[lane][self.sku[p]] = p
        self.wall_pallet = {self.sku[p]: p for p in self.wall_side}

    def _aisle(self, pallet: int) -> int:
        """+1 if the rack pallet is reached from the east, -1 if from the west."""
        x, y = self.wl.pallets[pallet].position
        racks = {tuple(p.position) for p in self.wl.pallets}
        return 1 if (x + 1, y) not in racks else -1

    def _stand(self, pallet: int, lane: int | None = None) -> Cell:
        """Where a robot stands to pick `pallet` (for a row pallet, from the given lane)."""
        x, y = self.slot[pallet]
        if pallet in self.wall_side:
            return (CORRIDOR[self.wall_side[pallet]], y)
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
        return pallet not in self.staged and self.wl.pallets[pallet].position.y <= ZONE_BOTTOM

    def _haul(self, robot: int, now: int) -> bool:
        f = self.fleet
        rx, ry = f.robot_cell[robot]
        zone_left = sum(1 for p in self.jobs if self._in_zone(p))

        def resting(cell: Cell) -> bool:
            return any(pr.end == INF for pr in f.rests.get(cell, ()))

        def distance(p: int) -> int:
            x, y = f.pallet_cell[p]
            return abs(x - rx) + abs(y - ry)

        tried = 0
        for pallet in sorted(self.jobs, key=lambda p: (not self._in_zone(p), distance(p))):
            (px, py), (sx, sy) = f.pallet_cell[pallet], self.slot[pallet]
            wall = pallet in self.wall_side
            stage = self._in_zone(pallet) and sy > ROW_Y[2] and not wall
            if not wall and not self._in_zone(pallet) and zone_left:
                continue
            # Cheap checks first: the cells this haul must find empty.
            if pallet in self.staged:
                needed = [(px, py + 1), (px, py + 2)]
            else:
                s = self._aisle(pallet)
                needed = [(px + s, py)] if wall else [(px + s, py), (px + 2 * s, py), (px + s, py + 1)]
            if not wall and not stage:
                needed += [(sx, sy), (sx, sy + 1), (sx, sy + 2)]
            if any(resting(c) for c in needed):
                continue
            tried += 1
            if tried > 3:
                break
            chain = Chain(f, robot, now)
            try:
                self._lift(chain, pallet)
                if wall:
                    chain.walk_to((CORRIDOR[self.wall_side[pallet]], sy), stay=1, limit=12000)
                    chain.undock()
                    lane_cells = {y for lane in LANES for y in lane}
                    chain.walk([(x, y) for x in SHELF_X for y in lane_cells], forever=True)
                elif stage:
                    spot = min(self.staging, key=lambda x: abs(x - px))
                    chain.walk_to((spot, STAGING_Y + 1), stay=1, forever=True, limit=12000)
                    chain.undock()
                else:
                    chain.walk_to((sx, sy + 1), stay=1, forever=True, limit=12000)  # push it up into its slot
                    chain.undock()
                chain.commit()
            except NoPlan:
                continue
            if stage:
                self.staging.remove(spot)
                self.staged.add(pallet)
            else:
                self.jobs.remove(pallet)
                self.ready_at[pallet] = chain.t
            return True
        return False

    def _lift(self, chain: Chain, pallet: int) -> None:
        """Dock `pallet` so that it ends up on the robot's north side (or its wall side)."""
        px, py = self.fleet.pallet_cell[pallet]
        if pallet in self.staged:  # staged pallets are open to the south
            chain.walk_to((px, py + 1), stay=1)
            chain.dock(pallet)
            return
        s = self._aisle(pallet)
        chain.walk_to((px + s, py), stay=2)
        chain.dock(pallet)
        if pallet in self.wall_side:  # it already hangs off the side it needs
            return
        chain.walk_to((px + 2 * s, py), stay=1)  # pull it into the aisle
        chain.undock()
        chain.walk_to((px + s, py + 1), stay=1)  # walk round to stand below it
        chain.dock(pallet)

    # -- pickers -----------------------------------------------------------------

    def _pickable(self, pallet: int, first: int, last: int) -> bool:
        return self.ready_at[pallet] <= first and last < self.gone_at[pallet]

    def _pick(self, chain: Chain, pallet: int, n: int) -> None:
        cell = self.slot[pallet]
        for _ in range(n):
            chain.act("pick", cell)
        last = chain.t - 1

        def effect() -> None:
            self.stock[pallet] -= n
            self.remaining[self.sku[pallet]] -= n
            self.last_pick[pallet] = max(self.last_pick[pallet], last)

        chain.on_commit.append(effect)
        self.planned[pallet] = self.planned.get(pallet, 0) + n

    def _wall_picks(self, chain: Chain, order: int, side: str, going_up: bool) -> None:
        """Pick the order's wall SKUs that stand on this side, in the order the robot passes them."""
        demand = self.wl.orders[order].demand
        here = [p for sku, p in self.wall_pallet.items() if sku in demand and self.wall_side[p] == side]
        for pallet in sorted(here, key=lambda p: self.slot[p][1], reverse=going_up):
            n = demand[self.sku[pallet]]
            chain.walk_to(self._stand(pallet), stay=n)
            if self.stock[pallet] - self.planned.get(pallet, 0) < n:  # this chain may pick from it twice
                self.starved.add(pallet)
                raise NoPlan("wall pallet is short")
            if not self._pickable(pallet, chain.t, chain.t + n - 1):
                raise NoPlan("wall pallet is away")
            self._pick(chain, pallet, n)

    def _turn_around(self, robot: int, now: int) -> bool:
        """At a lane end: finish this order in the corridor, then start the next one from there."""
        me = self.pickers[robot]
        if me.order is None and self.next_order >= len(self.wl.orders):
            return False
        chain = Chain(self.fleet, robot, now)
        self.planned = {}
        column = CORRIDOR[me.side]
        finished = me.order
        try:
            if finished is not None:
                self._wall_picks(chain, finished, me.side, going_up=True)
                chain.walk([(column + dx, 0) for dx in (-1, 0, 1)], stay=1)
                chain.act("fulfill", (0, 0))
            done_at = chain.t
            following = self.next_order if self.next_order < len(self.wl.orders) else None
            if following is not None:
                self._wall_picks(chain, following, me.side, going_up=False)
            entry = 3 if me.side == "L" else 56
            chain.walk([(entry, y) for y in LANES[me.lane]], forever=True)
            chain.commit()
        except NoPlan:
            return False
        if finished is not None:
            self.fulfilled += 1
            self.done_at = max(self.done_at, done_at)
        me.order = following
        me.stops = []
        if following is not None:
            self.next_order += 1
            demand = self.wl.orders[following].demand
            stops = [
                (self.lane_pallet[me.lane][s], n) for s, n in demand.items() if s not in self.wall_pallet
            ]
            me.stops = sorted(stops, key=lambda stop: self.slot[stop[0]][0], reverse=me.side == "R")
        return True

    def _next_stop(self, robot: int, now: int) -> bool:
        me = self.pickers[robot]
        f = self.fleet
        for i, (pallet, need) in enumerate(me.stops):
            n = min(need, self.stock[pallet])
            if n <= 0:
                self.starved.add(pallet)
                continue
            chain = Chain(f, robot, now)
            self.planned = {}
            try:
                chain.walk_to(self._stand(pallet, me.lane), stay=n, forever=True)
                if not self._pickable(pallet, chain.t, chain.t + n - 1):
                    continue
                self._pick(chain, pallet, n)
                chain.commit()
            except NoPlan:
                continue
            if n == need:
                del me.stops[i]
            else:
                me.stops[i] = (pallet, need - n)
            return True
        # Everything left is out of stock or away. Don't wait where the runner will need room:
        # the columns of what this picker waits for and of everything the runner is carrying,
        # with a column either side for the pallets it drags beside it.
        x, y = f.robot_cell[robot]
        needed = {self.slot[p][0] for p, _ in me.stops} | {self.slot[p][0] for p in self.refilling}
        avoid = {c + dx for c in needed for dx in (-1, 0, 1)}
        if x in avoid:
            for dx in (2, -2, 3, -3, 4, -4, 5, -5):
                if (x + dx) in SHELF_X and (x + dx) not in avoid:
                    chain = Chain(f, robot, now)
                    try:
                        chain.walk_to((x + dx, y), forever=True)
                        chain.commit()
                        return True
                    except NoPlan:
                        continue
        return False

    def _work_lane(self, robot: int, now: int) -> bool:
        me = self.pickers[robot]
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
    #
    # One trip refills up to three pallets: on row 39 the runner can't have a pallet on its
    # south side, which leaves west, east and north. A shelf pallet is always taken from
    # below, so it starts out on the north side. Every one but the last is then re-gripped
    # to the west or east, there in the lane: pull it down one cell, undock it, walk round
    # beside it, dock it again. On the way back each one is re-gripped to the north side
    # again (if it isn't already there) just before it is pushed up into its slot.
    #
    # The pallets of one trip come from one row, a few columns apart: lanes only meet at
    # their ends, and every timestep a pallet is away, pickers may be waiting for it. A wall
    # pallet (docked from the corridor, hanging off the side it goes back on) goes alone.

    def _left(self, p: int) -> float | None:
        """How long `p`'s stock lasts, as a fraction of the whole run. None: no refill needed."""
        if self.ready_at[p] == INF or self.gone_at[p] != INF:
            return None
        if p in self.starved:
            return -1.0
        rate = self.wl.total_demand[self.sku[p]] * self.share[p]
        still_needed = self.remaining[self.sku[p]] * self.share[p] * 0.8
        if self.stock[p] >= still_needed:
            return None  # enough for the rest of the run
        return self.stock[p] / rate

    def _choose_trip(self) -> list[int]:
        """The pallets for the next trip: the most urgent, if it is urgent, and up to two others."""
        candidates = sorted((left, p) for p in self.slot if (left := self._left(p)) is not None)
        if not candidates or candidates[0][0] >= URGENT:
            return []
        trip = [candidates[0][1]]
        for left, p in candidates[1:]:
            if len(trip) == MAX_CARRY or left >= COMPANION:
                break
            # Lanes only meet at their ends, so pallets in different rows are a long way apart
            # however close they look. Batch pallets from one row, close together. Wall pallets
            # go on their own.
            (ax, ay), (bx, by) = self._stand_below(trip[0]), self._stand_below(p)
            if ay != by or abs(ax - bx) > NEAR or {trip[0], p} & self.wall_side.keys():
                continue
            trip.append(p)
        return trip

    def _stand_below(self, pallet: int) -> Cell:
        """Where the runner stands to take `pallet` out of its slot or put it back."""
        if pallet in self.wall_side:
            return self._stand(pallet)
        sx, sy = self.slot[pallet]
        return (sx, sy + 1)

    def _collection_orders(self, trip: list[int]) -> list[list[int]]:
        """Orders to collect `trip` in, shortest walk first (ending with the walk down to row 39)."""
        rx, ry = self.fleet.robot_cell[RUNNER]
        orders = []
        for perm in permutations(trip):
            cost, (x, y) = 0, (rx, ry)
            for p in perm:
                sx, sy = self._stand_below(p)
                cost += abs(sx - x) + abs(sy - y)
                x, y = sx, sy
            orders.append((cost + BOTTOM - y, list(perm)))
        return [perm for _, perm in sorted(orders)]

    def _collect(self, chain: Chain, order: list[int]) -> dict[int, int]:
        """Dock every pallet in `order`, re-gripping all but the last shelf pallet to a side."""
        docked_at = {}
        last_shelf = next((p for p in reversed(order) if p not in self.wall_side), None)
        for pallet in order:
            chain.walk_to(self._stand_below(pallet), stay=2, limit=12000)
            chain.wait_until(self.last_pick[pallet] + 1)
            chain.dock(pallet)
            docked_at[pallet] = chain.t - 1
            if pallet in self.wall_side or pallet == last_shelf:
                continue
            x, y = chain.pos
            chain.walk_to((x, y + 1), stay=1)  # pull it down into the lane
            side = next(s for s in (WEST, EAST) if s not in {off for _, off in chain.carry})
            self._regrip(chain, pallet, side)
        return docked_at

    def _regrip(self, chain: Chain, pallet: int, side: Cell) -> None:
        """Undock `pallet` and dock it again so that it hangs off the robot's `side`."""
        px, py = chain.cell_of(pallet)
        chain.undock(pallet)
        chain.walk_to((px - side[0], py - side[1]), stay=1)
        chain.dock(pallet)

    def _run(self, now: int) -> bool:
        f = self.fleet
        if self.refilling:
            return self._bring_back(now)
        trip = self._choose_trip()
        # The full trip in its two shortest orders, then the most urgent pallet on its own,
        # which needs no re-gripping (a picker standing where a re-grip needs room can block it).
        attempts = self._collection_orders(trip)[:2] if trip else []
        if len(trip) > 1:
            attempts.append(trip[:1])
        for order in attempts:
            chain = Chain(f, RUNNER, now)
            try:
                docked_at = self._collect(chain, order)
                chain.walk([(x, BOTTOM) for x in range(WIDTH)], forever=True, limit=12000)
                chain.commit()
            except NoPlan:
                continue
            for pallet, t in docked_at.items():
                self.gone_at[pallet] = t
            self.refilling = list(order)
            self.trips += 1
            return True
        # Nothing to do, or nothing that can be done yet. Either way, don't rest in a lane:
        # a picker may need this very cell (and be what the trip is waiting for).
        if f.robot_cell[RUNNER][1] < 15:
            chain = Chain(f, RUNNER, now)
            try:
                chain.walk([(x, 16) for x in range(WIDTH)], forever=True)
                chain.commit()
                return True
            except NoPlan:
                return False
        return False

    def _bring_back(self, now: int) -> bool:
        """Put one carried pallet back in its slot (re-gripping it to the north side first)."""
        f = self.fleet
        carried = dict(f.carrying[RUNNER])
        rx, ry = f.robot_cell[RUNNER]

        def cost(p: int) -> tuple[bool, int]:
            sx, sy = self._stand_below(p)
            ready = p in self.wall_side or carried[p] == NORTH
            return (not ready, abs(sx - rx) + abs(sy - ry))

        north_taken = NORTH in carried.values()
        for pallet in sorted(self.refilling, key=cost):
            regrip = pallet not in self.wall_side and carried[pallet] != NORTH
            if regrip and north_taken:
                continue
            chain = Chain(f, RUNNER, now)
            try:
                if regrip:
                    if chain.pos[1] == BOTTOM:  # there's no room below the pallet on the bottom row
                        chain.walk_to((chain.pos[0], BOTTOM - 1), stay=1)
                    self._regrip(chain, pallet, NORTH)
                chain.walk_to(self._stand_below(pallet), stay=1, forever=True, limit=12000)
                chain.undock(pallet)
                chain.commit()
            except NoPlan:
                continue
            self.stock[pallet] = self.cap[pallet]
            self.ready_at[pallet] = chain.t
            self.gone_at[pallet] = INF
            self.refilling.remove(pallet)
            self.starved.discard(pallet)
            self.refills += 1
            return True
        return False

    # -- the clock -------------------------------------------------------------------

    def solve(self, setup_only: bool = False) -> Fleet:
        f = self.fleet
        robots = range(len(self.wl.robots))
        now = 0
        idle_since = 0
        while self.fulfilled < len(self.wl.orders) and not (setup_only and not self.jobs):
            acted = False
            for r in robots:
                if f.free_at[r] > now or self.sleep[r] > now:
                    continue
                if self.jobs:
                    ok = self._haul(r, now)
                elif r == RUNNER:
                    ok = self._run(now)
                else:
                    ok = self._work_lane(r, now)
                if ok:
                    acted = True
                else:
                    self.sleep[r] = now + 2
            if acted:
                idle_since = now
            if now - idle_since > 600 and all(f.free_at[r] <= now for r in robots):
                raise RuntimeError(
                    f"stuck at timestep {now}: {self.fulfilled} orders done, {len(self.jobs)} jobs left"
                )
            now = max(now + 1, min(max(f.free_at[r], self.sleep[r]) for r in robots))
        if not setup_only:
            f.actions = [a for a in f.actions if a[0] < self.done_at]
        return f


def solve(wl: Worklist) -> Solver:
    solver = Solver(wl)
    solver.solve()
    return solver
