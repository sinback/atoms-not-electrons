"""A doctored bound for the "comb and pit" layout: is it worth building?

    PYTHONPATH=src python3 -m fleet.analysis.comb_toy [--out DIR] [--top 1] [--look 1]

What is doctored: every pallet starts in place (no setup), and every SKU's capacity is
huge (no refills). What is real: five robots, the Big Order's 1,000 orders, one action a
timestep, and no two robots in one cell. The run writes a doctored worklist and a solution
file, so the referee can check the result:

    node vendor/ti-testbench/cli.mjs DIR/comb_solution.txt DIR/comb_worklist.txt

The layout (see `Layout`): nine pallet columns ("teeth") hang down from the top with a
one-cell corridor between each pair, holding the SKUs that need at most one refill. The
columns cycle through four quarter-sets of those SKUs, so a corridor sees two quarters and
two corridors that are two apart (mod 4) see all four. Below the teeth, a one-cell "hot
aisle" runs between two rows that hold every SKU needing two or more refills, and the
single-pallet SKUs. An order is one U: down a corridor, through the aisle, up another.

Robots plan one whole order at a time against a table of who is where and when (as in
`fleet/core.py`, but robots here never carry a pallet, so it is far simpler). First to
book wins; a robot with no plan stays where it is.
"""

from __future__ import annotations

import argparse
import collections
import heapq
import math
from pathlib import Path

W, H = 60, 40
BIG = 10**6
DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def read_worklist(path):
    lines = Path(path).read_text().split("\n")
    i = 0
    nr = int(lines[i])
    i += 1 + nr
    ns = int(lines[i])
    caps = [int(lines[i + 1 + k]) for k in range(ns)]
    i += 1 + ns
    npal = int(lines[i])
    pallets = [tuple(map(int, lines[i + 1 + k].split())) for k in range(npal)]
    i += 1 + npal
    no = int(lines[i])
    orders = [list(map(int, lines[i + 1 + k].split())) for k in range(no)]
    return nr, caps, pallets, orders


class Layout:
    """Where every pallet stands, and where a robot stands to pick each one."""

    def __init__(self, caps, pallets, orders, top=2, x0=None, oneway=True):
        ns = len(caps)
        copies = collections.Counter(p[2] for p in pallets)
        demand = collections.Counter(s for o in orders for s in o)
        refills = {s: max(0, math.ceil(demand[s] / caps[s]) - copies[s]) for s in range(ns)}
        self.hot = sorted(
            (s for s in range(ns) if refills[s] >= 2 or copies[s] == 1),
            key=lambda s: -demand[s],
        )
        tail = [s for s in range(ns) if s not in self.hot]
        # Quarter 0 stands in three columns, so it takes three-copy SKUs only.
        three = sorted((s for s in tail if copies[s] >= 3), key=lambda s: -demand[s])
        size = math.ceil(len(tail) / 4)
        quarters = [three[:size]]
        rest = sorted((s for s in tail if s not in quarters[0]), key=lambda s: -demand[s])
        for q in range(3):
            quarters.append(rest[q::3])
        self.tooth = max(len(q) for q in quarters)
        self.top = top  # y of the teeth's first pallet; rows above it are free
        self.x0 = x0 if x0 is not None else (W - 17) // 2
        self.corridors = [self.x0 + 1 + 2 * j for j in range(8)]
        self.conn = top + self.tooth  # the connector aisle under the teeth
        self.aisle = self.conn + 2
        self.pallet_at = {}  # cell -> sku
        # corridor index -> {sku: (stand cell, pallet cell)}
        self.in_corridor = [{} for _ in range(8)]
        for col in range(9):
            x = self.x0 + 2 * col
            # Busiest at the top in even quarters and at the bottom in odd ones: no reason
            # yet to prefer either, and it keeps two robots in one corridor apart.
            skus = quarters[col % 4]
            for k, s in enumerate(skus):
                y = top + k
                self.pallet_at[(x, y)] = s
                for j in (col - 1, col):
                    if 0 <= j < 8:
                        self.in_corridor[j][s] = ((self.corridors[j], y), (x, y))
        # Hot aisle: busiest in the middle, alternating rows.
        self.in_aisle = {}
        n = math.ceil(len(self.hot) / 2)
        self.ax0 = self.x0 + (17 - n) // 2
        slots = sorted(range(n), key=lambda k: abs(k - (n - 1) / 2))
        for k, s in enumerate(self.hot):
            x = self.ax0 + slots[k // 2]
            y = self.aisle - 1 if k % 2 == 0 else self.aisle + 1
            self.pallet_at[(x, y)] = s
            self.in_aisle[s] = ((x, self.aisle), (x, y))
        self.pairs = [(a, b) for a in range(8) for b in range(8) if (a - b) % 4 == 2]
        if oneway:
            # Down the four western corridors, east along the aisle, up the eastern four.
            self.pairs = [(a, b) for a, b in self.pairs if a < 4 <= b]
        self.routes = [(a, b, e) for a, b in self.pairs for e in ((True,) if oneway else (True, False))]
        # Robots keep to the comb: the rows above it, its corridors, the connector, the
        # aisle and the two cells that join them. It keeps a failed route search small.
        xs = range(self.x0 - 2, self.x0 + 19)
        # Row 0 is open only above the corridors: each such cell is a dead end where a
        # robot fulfills and may rest, because nobody ever walks through it.
        self.pockets = [(x, 0) for x in self.corridors]
        self.open = {(x, y) for x in xs for y in (*range(1, top), self.conn, self.aisle)}
        self.open |= set(self.pockets)
        self.open |= {(x, y) for x in self.corridors for y in range(top, self.conn)}
        self.open |= {(x, self.aisle - 1) for x in xs} | {(x, self.aisle + 1) for x in xs}
        self.open -= set(self.pallet_at)

    def stops(self, order, route):
        """The (stand cell, pallet cell, count) stops of one U, in walking order."""
        a, b, eastward = route
        need = collections.Counter(order)
        down, up, mid = [], [], []
        for s, n in need.items():
            if s in self.in_aisle:
                mid.append((*self.in_aisle[s], n))
            elif s in self.in_corridor[a]:
                down.append((*self.in_corridor[a][s], n))
            else:
                up.append((*self.in_corridor[b][s], n))
        down.sort(key=lambda st: st[0][1])
        up.sort(key=lambda st: -st[0][1])
        mid.sort(key=lambda st: st[0][0], reverse=not eastward)
        return down + mid + up

    def end_x(self, route):
        return self.corridors[route[1]]

    def start_x(self, route):
        return self.corridors[route[0]]


class LayoutAB:
    """The pit turned on its side: refill SKUs get corridors of their own.

    From the west: two "A" corridors holding the half of the catalogue that needs the most
    refills, with a two-cell service lane between them, so that a pallet on a wall facing
    the lane can be pulled out sideways and driven down; then four "B" corridors with
    shared walls, holding the other half. The single-pallet SKUs stand as an island row
    under the middle.
    An order is one U through one A and one B corridor. Traffic is one-way: down A1 and
    up B1 or B2; down B3 or B4 and up A2.
    """

    def __init__(self, caps, pallets, orders, top=2, x0=None):
        ns = len(caps)
        copies = collections.Counter(p[2] for p in pallets)
        demand = collections.Counter(s for o in orders for s in o)
        refills = {s: max(0, math.ceil(demand[s] / caps[s]) - copies[s]) for s in range(ns)}
        singles = [s for s in range(ns) if copies[s] == 1]
        rest = [s for s in range(ns) if copies[s] > 1]
        # B takes the three-copy SKUs with the fewest refills for its tripled column,
        # then the least-refilled of what is left; A takes everything else.
        calm = sorted(rest, key=lambda s: (refills[s], demand[s]))
        nb = len(rest) // 2 // 2
        b1 = [s for s in calm if copies[s] >= 3][:nb]
        b2 = [s for s in calm if s not in b1][:nb]
        a_skus = sorted((s for s in rest if s not in b1 and s not in b2), key=lambda s: refills[s])
        self.hot = [s for s in a_skus if refills[s] >= 2]
        self.unreachable_refills = sum(refills[s] for s in b1 + b2)
        self.tooth = max(nb, math.ceil(len(a_skus) / 2))
        self.top = top
        self.x0 = x0 if x0 is not None else (W - 17) // 2
        self.conn = top + self.tooth
        x0 = self.x0
        ys = range(top, self.conn)
        self.pallet_at = {}
        # x offsets:  0 A1 2 | 3 4 service lane | 5 A2 7 | 8 B1 10 B2 12 B3 14 B4 16
        self.corridors = [x0 + 1, x0 + 6, x0 + 9, x0 + 11, x0 + 13, x0 + 15]
        self.in_corridor = [{} for _ in self.corridors]
        # A corridors: the half of A needing the most refills stands on the walls that
        # face the service lane, most-refilled at the bottom, nearest the bottom row.
        half = len(a_skus) // 2
        outer, inner = a_skus[:half], a_skus[half:]
        for j, (cx, out_dx) in enumerate(((x0 + 1, -1), (x0 + 6, 1))):
            for skus, dx in ((outer, out_dx), (inner, -out_dx)):
                for k, s in enumerate(skus):
                    y = self.conn - len(skus) + k
                    self.pallet_at[(cx + dx, y)] = s
                    self.in_corridor[j][s] = ((cx, y), (cx + dx, y))
        for col, skus in enumerate((b1, b2, b1, b2, b1)):
            x = x0 + 8 + 2 * col
            for k, s in enumerate(skus):
                y = top + k
                self.pallet_at[(x, y)] = s
                for j in (col - 1, col):
                    if 0 <= j < 4:
                        self.in_corridor[2 + j][s] = ((x + (1 if j == col else -1), y), (x, y))
        # Singles: an island row under the middle, which every route crosses. Picked from
        # above going east and from below going west. Busiest furthest west, because a
        # robot going up B1 has to overshoot to reach the last two.
        self.island = {}
        for k, s in enumerate(sorted(singles, key=lambda s: -demand[s])):
            x = x0 + 7 + k
            self.pallet_at[(x, self.conn + 1)] = s
            self.island[s] = x
        self.routes = [(0, 2, True), (0, 3, True), (4, 1, False), (5, 1, False)]
        xs = range(x0 - 1, x0 + 18)
        self.pockets = [(x, 0) for x in (*self.corridors, x0 + 3)]
        self.open = {(x, y) for x in xs for y in (*range(1, top), *range(self.conn, self.conn + 3))}
        self.open |= {(x, y) for x in self.corridors for y in ys} | set(self.pockets)
        self.open -= set(self.pallet_at)

    def stops(self, order, route):
        a, b, eastward = route
        need = collections.Counter(order)
        down, up, mid = [], [], []
        for s, n in need.items():
            if s in self.island:
                x = self.island[s]
                y = self.conn if eastward else self.conn + 2
                mid.append(((x, y), (x, self.conn + 1), n))
            elif s in self.in_corridor[a]:
                down.append((*self.in_corridor[a][s], n))
            else:
                up.append((*self.in_corridor[b][s], n))
        down.sort(key=lambda st: st[0][1])
        up.sort(key=lambda st: -st[0][1])
        mid.sort(key=lambda st: st[0][0], reverse=not eastward)
        return down + mid + up

    def end_x(self, route):
        return self.corridors[route[1]]

    def start_x(self, route):
        return self.corridors[route[0]]


class LayoutRing(LayoutAB):
    """One loop that every robot walks the same way round, one lap per order.

    Two corridors three cells apart: down the west one, up the east one. Each sees an
    outer column (open floor behind it, so its pallets can be pulled out sideways) and an
    inner column (back to back with the other corridor's). With one ring, one copy of each
    SKU stands, 100 pallets in all, and the other 140 are spares. With two rings side by
    side, the column between them is shared: it holds the single-pallet SKUs and 20 more.
    """

    def __init__(self, caps, pallets, orders, top=2, x0=None, rings=1):
        ns = len(caps)
        copies = collections.Counter(p[2] for p in pallets)
        demand = collections.Counter(s for o in orders for s in o)
        loads = {s: demand[s] / caps[s] for s in range(ns)}
        self.hot = []
        self.island = {}
        self.top = top
        self.pallet_at = {}
        if rings == 1:
            # Outer columns take the SKUs that will be swapped most; busiest lowest.
            by_load = sorted(range(ns), key=lambda s: -loads[s])
            columns = {-1: by_load[0:50:2], 4: by_load[1:50:2], 1: by_load[50::2], 2: by_load[51::2]}
            self.tooth = 25
            self.x0 = x0 if x0 is not None else W // 2 - 2
            self.corridors = [self.x0, self.x0 + 3]
            self.routes = [(0, 1, True)]
            sees = {-1: [0], 1: [0], 2: [1], 4: [1]}
        else:
            shared = [s for s in range(ns) if copies[s] == 1]
            rest = sorted((s for s in range(ns) if copies[s] > 1), key=lambda s: loads[s])
            shared += rest[: 25 - len(shared)]
            rest = sorted((s for s in rest if s not in shared), key=lambda s: -loads[s])
            outer, in1, in2 = rest[0::3], rest[1::3], rest[2::3]
            columns = {-1: outer, 1: in1, 2: in2, 4: shared, 6: in2, 7: in1, 9: outer}
            self.tooth = 25
            self.x0 = x0 if x0 is not None else W // 2 - 4
            self.corridors = [self.x0, self.x0 + 3, self.x0 + 5, self.x0 + 8]
            self.routes = [(0, 1, True), (2, 3, True)]
            sees = {-1: [0], 1: [0], 2: [1], 4: [1, 2], 6: [2], 7: [3], 9: [3]}
        self.conn = top + self.tooth
        self.in_corridor = [{} for _ in self.corridors]
        for dx, skus in columns.items():
            for k, s in enumerate(skus):
                cell = (self.x0 + dx, self.conn - 1 - k)
                self.pallet_at[cell] = s
                for j in sees[dx]:
                    self.in_corridor[j][s] = ((self.corridors[j], cell[1]), cell)
        self.serviceable = {
            c
            for c in self.pallet_at
            if c[0] in (self.x0 - 1, self.corridors[-1] + 1) or c[1] in (top, self.conn - 1)
        }
        # Spare pockets either side: with too few, a robot can find no cell that is free
        # for good to end its order on, and the whole fleet waits for one.
        xs = range(self.x0 - 9, self.corridors[-1] + 10)
        self.pockets = [(x, 0) for x in xs if (x - self.x0) % 2 == 1]
        self.pockets.sort(key=lambda c: abs(c[0] - self.x0 - 1))
        self.open = {(x, y) for x in xs for y in range(1, top)}
        self.open |= {(x, self.conn) for x in range(self.x0, self.corridors[-1] + 1)}
        self.open |= {(x, y) for x in self.corridors for y in range(top, self.conn)}
        self.open |= set(self.pockets)
        self.open -= set(self.pallet_at)


class Table:
    """Who is in which cell at which timestep."""

    def __init__(self, layout, starts):
        self.open = layout.open
        self.at = {}  # (cell, t) -> robot
        self.last = {}  # cell -> last timestep anyone has booked it
        self.rest = {}  # cell -> (robot, from t): parked with no plan
        self.fields = {}
        for r, cell in enumerate(starts):
            self.rest[cell] = (r, 0)

    def free(self, cell, t, robot):
        if (cell, t) in self.at:
            return False
        parked = self.rest.get(cell)
        return parked is None or parked[0] == robot or parked[1] > t

    def free_span(self, cell, t0, t1, robot):
        return all(self.free(cell, t, robot) for t in range(t0, t1 + 1))

    def free_forever(self, cell, t, robot):
        parked = self.rest.get(cell)
        if parked is not None and parked[0] != robot:
            return False
        return self.last.get(cell, -1) < t

    def field(self, goal):
        """Moves from every open cell to `goal`, ignoring robots."""
        f = self.fields.get(goal)
        if f is None:
            f = {goal: 0}
            queue = collections.deque([goal])
            while queue:
                x, y = queue.popleft()
                for dx, dy in DIRS:
                    c = (x + dx, y + dy)
                    if c in self.open and c not in f:
                        f[c] = f[(x, y)] + 1
                        queue.append(c)
            self.fields[goal] = f
        return f

    def walk(self, robot, start, t0, goal, hold, forever=False, patience=30):
        """Earliest arrival at `goal` such that the robot can then stand there for `hold`
        more timesteps (and, with `forever`, for good). Returns the cells for t0+1..arrival,
        or None."""
        dist = self.field(goal)
        if start not in dist:
            return None
        heap = [(t0 + dist[start], t0, start)]
        came = {(start, t0): None}
        deadline = t0 + dist[start] + patience
        while heap:
            _, t, cell = heapq.heappop(heap)
            if (
                cell == goal
                and self.free_span(cell, t + 1, t + hold, robot)
                and (not forever or self.free_forever(cell, t + hold, robot))
            ):
                path = []
                key = (cell, t)
                while came[key] is not None:
                    path.append(key[0])
                    key = came[key]
                return path[::-1]
            if t >= deadline:
                continue
            for dx, dy in (*DIRS, (0, 0)):
                c = (cell[0] + dx, cell[1] + dy)
                if c not in dist or (c, t + 1) in came or not self.free(c, t + 1, robot):
                    continue
                other = self.at.get((c, t))
                if other is not None and c != cell and self.at.get((cell, t + 1)) == other:
                    continue  # a head-on swap
                came[(c, t + 1)] = (cell, t)
                heapq.heappush(heap, (t + 1 + dist[c], t + 1, c))
        return None

    def book(self, robot, t0, cells):
        """`cells[k]` is where the robot is in state t0 + 1 + k."""
        for k, cell in enumerate(cells):
            t = t0 + 1 + k
            assert self.free(cell, t, robot), (robot, cell, t)
            self.at[(cell, t)] = robot
            if self.last.get(cell, -1) < t:
                self.last[cell] = t


def plan_order(table, layout, robot, start, t0, order, route, stock=None):
    """One order as one U. Returns (finish time, cells for t0+1.., actions) or None.

    With `stock` (a `Stock`), a route that needs more than a pallet holds, or reaches a
    pallet before it is back from a refill, doesn't plan."""
    cells, actions = [], []
    pos, t = start, t0
    stops = layout.stops(order, route)
    if stock is not None and any(stock.count[pallet] < n for _, pallet, n in stops):
        return None
    for stand, pallet, n in stops:
        path = table.walk(robot, pos, t, stand, n)
        if path is None:
            return None
        if stock is not None and stock.back_at.get(pallet, 0) > t + len(path):
            return None
        for c in path:
            if c != pos:  # a repeated cell is a wait: no action
                actions.append((t, "move", c))
            pos = c
            t += 1
        cells.extend(path)
        for _ in range(n):
            actions.append((t, "pick", pallet))
            t += 1
        cells.extend([stand] * n)
        pos = stand
    best = None
    near = sorted(layout.pockets, key=lambda c: abs(c[0] - layout.end_x(route)))
    for goal in near[:8]:
        path = table.walk(robot, pos, t, goal, 1, forever=True)
        if path is not None and (best is None or len(path) < len(best)):
            best = path
            if goal == near[0]:
                break
    if best is None:
        return None
    for c in best:
        if c != pos:
            actions.append((t, "move", c))
        pos = c
        t += 1
    actions.append((t, "fulfill", (0, 0)))
    cells.extend(best)
    cells.append(pos)
    return t + 1, cells, actions


class Stock:
    """Real capacities, with a refill modelled by its cost and not by its route.

    A refill takes one robot out of the fleet for the time it would need to drive the
    pallet to the bottom row and back, and the pallet is away for that long. The robot is
    not moved on the floor (it stays parked in its pocket), so this is still a bound: the
    runner never gets in a picker's way. `dig` is extra time for a pallet that doesn't
    face the service lane or stand on the island.
    """

    def __init__(self, layout, caps, orders, low=20, dig=60, handling=8):
        self.layout = layout
        self.cap = {cell: caps[s] for cell, s in layout.pallet_at.items()}
        self.count = dict(self.cap)
        self.back_at = {}
        self.last_pick = collections.Counter()
        self.left = collections.Counter(s for o in orders for s in o)  # demand not yet planned
        self.low, self.dig, self.handling = low, dig, handling
        self.trips = self.refills = self.dug = self.robot_time = 0

    def easy(self, cell):
        if hasattr(self.layout, "serviceable"):
            return cell in self.layout.serviceable
        x0 = self.layout.x0
        return cell[0] in (x0 + 2, x0 + 5) or cell[1] == self.layout.conn + 1

    def took(self, order, picks):
        for s in order:
            self.left[s] -= 1
        for t, pallet in picks:
            self.count[pallet] -= 1
            self.last_pick[pallet] = max(self.last_pick[pallet], t + 1)

    def wanted(self, t, patience=10):
        """Pallets to refill now, most urgent first, then ones worth taking along.

        A pallet is wanted when it is low and the SKU's standing copies together can't
        cover the demand still to come (so a copy is never refilled just because the
        robots happened to favour it). One that picks are booked on for more than
        `patience` timesteps yet is left for a later robot."""
        standing = collections.Counter()
        for cell, n in self.count.items():
            standing[self.layout.pallet_at[cell]] += n
        urgent, along = [], []
        for cell, n in self.count.items():
            s = self.layout.pallet_at[cell]
            if standing[s] >= self.left[s] or self.back_at.get(cell, 0) > t:
                continue
            if self.last_pick[cell] > t + patience:
                continue
            if n < self.low:
                urgent.append((n, cell))
            elif n < 3 * self.low and self.easy(cell):
                along.append((n, cell))
        if not urgent:
            return []
        return [c for _, c in sorted(urgent)] + [c for _, c in sorted(along)]

    def trip(self, t0, cells):
        """Refill `cells` (one, or two that both face the service lane) in one trip.
        Returns when the robot is free again."""
        start = max([t0] + [self.last_pick[c] for c in cells])
        time = max(2 * (H - 1 - c[1]) + self.handling for c in cells)
        time += (len(cells) - 1) * self.handling
        for c in cells:
            if not self.easy(c):
                time += self.dig
                self.dug += 1
            self.count[c] = self.cap[c]
            self.back_at[c] = start + time
        self.trips += 1
        self.refills += len(cells)
        self.robot_time += start + time - t0
        return start + time


def solve(
    caps, pallets, orders, top=2, look=1, tries=4, oneway=True, kind="ab", stock=False, low=20, log=None
):
    if kind == "ab":
        layout = LayoutAB(caps, pallets, orders, top=top)
    elif kind in ("ring", "ring2"):
        layout = LayoutRing(caps, pallets, orders, top=top, rings=1 if kind == "ring" else 2)
    else:
        layout = Layout(caps, pallets, orders, top=top, oneway=oneway)
    starts = layout.pockets[:5]
    table = Table(layout, starts)
    pos = dict(enumerate(starts))
    waiting = list(range(len(orders)))
    ready = [(0, r) for r in range(len(starts))]
    heapq.heapify(ready)
    lines = []
    finish = 0
    stuck = 0
    stock = Stock(layout, caps, orders, low=low) if stock else None
    while waiting:
        t0, r = heapq.heappop(ready)
        if stock is not None:
            want = stock.wanted(t0)
            if want:
                cells = want[:1]
                if stock.easy(cells[0]):
                    cells += [c for c in want[1:] if stock.easy(c)][:1]
                free = stock.trip(t0, cells)
                table.book(r, t0, [pos[r]] * (free - t0))
                table.rest[pos[r]] = (r, free)
                finish = max(finish, free)
                heapq.heappush(ready, (free, r))
                continue
        best = None
        for o in waiting[:look]:
            order = orders[o]
            options = sorted(layout.routes, key=lambda rt: abs(layout.start_x(rt) - pos[r][0]))
            for route in options[:tries]:
                plan = plan_order(table, layout, r, pos[r], t0, order, route, stock)
                over = None if plan is None else plan[0] - len(order)
                if plan is not None and (best is None or over < best[0][0] - len(orders[best[1]])):
                    best = (plan, o)
        if best is None and stock is not None:
            # No order plans. If the first one is short of stock on its nearest route
            # (split between copies near the end of the run), refill what it lacks.
            short = [
                c
                for _, c, n in layout.stops(orders[waiting[0]], options[0])
                if stock.count[c] < n and stock.back_at.get(c, 0) <= t0
            ]
            if short:
                free = stock.trip(t0, short[:2] if all(map(stock.easy, short[:2])) else short[:1])
                table.book(r, t0, [pos[r]] * (free - t0))
                table.rest[pos[r]] = (r, free)
                finish = max(finish, free)
                heapq.heappush(ready, (free, r))
                continue
        if best is None:
            # Nothing plans from here right now: stay one timestep and try again.
            stuck += 1
            assert stuck < 100000, "the fleet is stuck"
            table.book(r, t0, [pos[r]])
            table.rest[pos[r]] = (r, t0 + 1)
            heapq.heappush(ready, (t0 + 1, r))
            continue
        (end, cells, actions), o = best
        waiting.remove(o)
        if stock is not None:
            stock.took(orders[o], [(t, c) for t, kind, c in actions if kind == "pick"])
        del table.rest[pos[r]]
        table.book(r, t0, cells)
        pos[r] = cells[-1]
        table.rest[pos[r]] = (r, end)
        lines.extend((t, r, kind, c) for t, kind, c in actions)
        finish = max(finish, end)
        if log is not None:
            log.append((r, o, t0, end, len(orders[o])))
        heapq.heappush(ready, (end, r))
    lines.sort()
    return layout, starts, finish, lines, stuck, stock


def doctored_worklist(layout, starts, caps, orders):
    out = [str(len(starts))]
    out += [f"{x} {y}" for x, y in starts]
    out.append(str(len(caps)))
    out += [str(BIG)] * len(caps)
    out.append(str(len(layout.pallet_at)))
    out += [f"{x} {y} {s}" for (x, y), s in sorted(layout.pallet_at.items())]
    out.append(str(len(orders)))
    out += [" ".join(map(str, o)) for o in orders]
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--worklist", default="worklists/BIG_ORDER.txt")
    ap.add_argument("--out", default="solutions")
    ap.add_argument("--top", type=int, default=2, help="y of the first pallet in each tooth")
    ap.add_argument("--look", type=int, default=1, help="waiting orders tried per free robot")
    ap.add_argument("--stock", action="store_true", help="real capacities; refills cost time")
    ap.add_argument("--low", type=int, default=20, help="refill a pallet holding fewer")
    ap.add_argument("--layout", choices=("ab", "pit", "ring", "ring2"), default="ab")
    ap.add_argument("--free", action="store_true", help="no one-way rule")
    ap.add_argument("--tries", type=int, default=4, help="routes tried per order")
    args = ap.parse_args()
    _, caps, pallets, orders = read_worklist(args.worklist)
    log = []
    layout, starts, finish, lines, stuck, stock = solve(
        caps,
        pallets,
        orders,
        top=args.top,
        look=args.look,
        tries=args.tries,
        oneway=not args.free,
        kind=args.layout,
        stock=args.stock,
        low=args.low,
        log=log,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "comb_worklist.txt").write_text(doctored_worklist(layout, starts, caps, orders))
    (out / "comb_solution.txt").write_text(
        "".join(f"{t} {r} {kind} {c[0]} {c[1]}\n" for t, r, kind, c in lines)
    )
    moves = sum(1 for line in lines if line[2] == "move")
    picks = sum(1 for line in lines if line[2] == "pick")
    busy = len(lines)
    print(f"{args.layout}: hot SKUs {len(layout.hot)}, tooth length {layout.tooth}")
    print(
        f"finish {finish}; per order: picks {picks / 1000:.1f}, moves {moves / 1000:.1f}, "
        f"idle {(finish * len(starts) - busy) / 1000:.1f}; stuck waits {stuck}"
    )
    if stock is not None:
        print(
            f"refills {stock.refills} in {stock.trips} trips, {stock.dug} dug out, "
            f"{stock.robot_time / 1000:.1f} robot-timesteps per order"
        )


if __name__ == "__main__":
    main()
