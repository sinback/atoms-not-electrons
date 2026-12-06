"""Shared machinery for the naive single-robot solvers.

One robot acts; the other robots never move and are treated as walls. `Driver` tracks
just enough warehouse state to plan the next action (where the pallets are, what they
hold, what the robot carries) and records every action as a solution-file line.

This is bookkeeping for a solver, not a validator. The referee
(`node vendor/ti-testbench/cli.mjs`) decides whether the output is valid.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Iterable

from warehouse.model import Grid, Worklist

Cell = tuple[int, int]
STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))


class NoRoute(Exception):
    """The solver asked for a route that doesn't exist. Always a solver bug."""


class Driver:
    def __init__(self, wl: Worklist, robot: int = 0) -> None:
        self.grid = Grid()
        self.robot = robot
        self.pos: Cell = tuple(wl.robots[robot].position)
        self.walls: set[Cell] = {tuple(r.position) for r in wl.robots}
        self.pallet_pos: list[Cell] = [tuple(p.position) for p in wl.pallets]
        self.pallet_sku = [p.sku for p in wl.pallets]
        self.capacity = [wl.sku_capacities[p.sku] for p in wl.pallets]
        self.count = list(self.capacity)
        self.pallet_at: dict[Cell, int] = {c: i for i, c in enumerate(self.pallet_pos)}
        self.storage: Counter[int] = Counter()
        self.open_orders = {frozenset(o.demand.items()) for o in wl.orders}
        self.t = 0
        self.lines: list[str] = []
        self.refills = 0
        self._park_idle_robots(wl)
        self.walls.discard(self.pos)

    def _park_idle_robots(self, wl: Worklist) -> None:
        """Send the other robots, one at a time, to the right-hand wall of the middle cross-aisle.

        Left where they start, they box in pallets (robot 1 stands exactly where pallet 77
        would have to be pulled out). Parked, they're out of every route we use.
        """
        bays = [(self.grid.width - 1, y) for y in range(18, 22)]
        for r in wl.robots:
            if r.id == self.robot:
                continue
            start: Cell = tuple(r.position)
            self.walls.discard(start)
            bay = next(b for b in bays if b not in self.walls)
            for cell in self.route(start, lambda c, bay=bay: c == bay):
                self.lines.append(f"{self.t} {r.id} move {cell[0]} {cell[1]}")
                self.t += 1
            self.walls.add(bay)

    # -- low-level actions -------------------------------------------------

    def _emit(self, kind: str, target: Cell) -> None:
        self.lines.append(f"{self.t} {self.robot} {kind} {target[0]} {target[1]}")
        self.t += 1

    def free(self, cell: Cell) -> bool:
        x, y = cell
        return (
            0 <= x < self.grid.width
            and 0 <= y < self.grid.height
            and cell not in self.pallet_at
            and cell not in self.walls
        )

    def neighbours(self, cell: Cell) -> list[Cell]:
        return [(cell[0] + dx, cell[1] + dy) for dx, dy in STEPS]

    def pick(self, pallet: int, n: int) -> None:
        assert self.pallet_pos[pallet] in self.neighbours(self.pos), "pick from a non-adjacent pallet"
        assert self.count[pallet] >= n, "pick from a pallet without enough stock"
        for _ in range(n):
            self._emit("pick", self.pallet_pos[pallet])
        self.count[pallet] -= n
        self.storage[self.pallet_sku[pallet]] += n

    def fulfill(self) -> None:
        self.walk_to(lambda c: c[1] == self.grid.fulfillment_row)
        key = frozenset(self.storage.items())
        assert key in self.open_orders, "storage doesn't match an open order"
        self.open_orders.remove(key)
        self.storage.clear()
        self._emit("fulfill", (0, 0))

    # -- moving without a pallet -------------------------------------------

    def route(self, start: Cell, is_goal: Callable[[Cell], bool]) -> list[Cell]:
        """Shortest route over free cells from `start` to the nearest goal cell (excluding `start`)."""
        if is_goal(start):
            return []
        came_from: dict[Cell, Cell] = {start: start}
        queue = deque([start])
        while queue:
            cell = queue.popleft()
            for nxt in self.neighbours(cell):
                if nxt in came_from or not self.free(nxt):
                    continue
                came_from[nxt] = cell
                if is_goal(nxt):
                    path = [nxt]
                    while came_from[path[-1]] != start:
                        path.append(came_from[path[-1]])
                    return path[::-1]
                queue.append(nxt)
        raise NoRoute(f"no route from {start}")

    def walk(self, path: Iterable[Cell]) -> None:
        for cell in path:
            self._emit("move", cell)
            self.pos = cell

    def walk_to(self, is_goal: Callable[[Cell], bool]) -> None:
        self.walk(self.route(self.pos, is_goal))

    def walk_beside(self, pallet: int) -> None:
        beside = set(self.neighbours(self.pallet_pos[pallet]))
        self.walk_to(lambda c: c in beside)

    def distances(self) -> dict[Cell, int]:
        """Walking distance from the robot to every reachable free cell."""
        dist = {self.pos: 0}
        queue = deque([self.pos])
        while queue:
            cell = queue.popleft()
            for nxt in self.neighbours(cell):
                if nxt not in dist and self.free(nxt):
                    dist[nxt] = dist[cell] + 1
                    queue.append(nxt)
        return dist

    # -- moving with one docked pallet ---------------------------------------

    def drag_route(self, pallet: int, start: Cell, is_goal: Callable[[Cell], bool]) -> list[Cell] | None:
        """Route for the robot from `start` (beside `pallet`, docked) to the nearest goal cell.

        The pallet keeps its offset from the robot, so both cells must be free at every
        step. The robot may step into the cell its own pallet is leaving, and vice versa.
        Returns None if there's no such route.
        """
        px, py = self.pallet_pos[pallet]
        off = (px - start[0], py - start[1])
        del self.pallet_at[(px, py)]  # the pair moves together, so it never blocks itself
        try:
            if is_goal(start):
                return []
            came_from: dict[Cell, Cell] = {start: start}
            queue = deque([start])
            while queue:
                cell = queue.popleft()
                for nxt in self.neighbours(cell):
                    if nxt in came_from or not self.free(nxt):
                        continue
                    if not self.free((nxt[0] + off[0], nxt[1] + off[1])):
                        continue
                    came_from[nxt] = cell
                    if is_goal(nxt):
                        path = [nxt]
                        while came_from[path[-1]] != start:
                            path.append(came_from[path[-1]])
                        return path[::-1]
                    queue.append(nxt)
            return None
        finally:
            self.pallet_at[(px, py)] = pallet

    def dock(self, pallet: int) -> None:
        assert self.pallet_pos[pallet] in self.neighbours(self.pos), "dock a non-adjacent pallet"
        self._emit("dock", self.pallet_pos[pallet])

    def undock(self, pallet: int) -> None:
        self._emit("undock", self.pallet_pos[pallet])

    def drag(self, pallet: int, path: Iterable[Cell]) -> None:
        """Walk `path` with `pallet` docked. Refills it whenever the robot stands on the bottom row."""
        for cell in path:
            px, py = self.pallet_pos[pallet]
            moved = (px + cell[0] - self.pos[0], py + cell[1] - self.pos[1])
            self._emit("move", cell)
            del self.pallet_at[(px, py)]
            self.pallet_at[moved] = pallet
            self.pallet_pos[pallet] = moved
            self.pos = cell
            if cell[1] == self.grid.replenishment_row:
                self.count[pallet] = self.capacity[pallet]

    def refill(self, pallet: int) -> None:
        """Drag `pallet` to the bottom row and put it back exactly where it was.

        Tries every free cell beside the pallet as the place to dock from, and takes the
        cheapest round trip. The robot ends on the cell it docked from.
        """
        bottom = self.grid.replenishment_row
        dist = self.distances()
        best: tuple[int, Cell, list[Cell]] | None = None
        for cell in self.neighbours(self.pallet_pos[pallet]):
            if cell not in dist:
                continue
            down = self.drag_route(pallet, cell, lambda c: c[1] == bottom)
            if down is None:
                continue
            cost = dist[cell] + 2 * len(down)
            if best is None or cost < best[0]:
                best = (cost, cell, down)
        if best is None:
            raise NoRoute(f"pallet {pallet} at {self.pallet_pos[pallet]} can't reach the bottom row")
        _, cell, down = best
        self.walk_to(lambda c: c == cell)
        self.dock(pallet)
        self.drag(pallet, down)
        self.drag(pallet, [*down[-2::-1], cell])
        self.undock(pallet)
        self.refills += 1

    def take(self, pallet: int, n: int) -> None:
        """Pick `n` items from `pallet` (the robot must be beside it), refilling it whenever it runs dry.

        Because an emptied pallet is refilled straight away, no pallet is ever found empty.
        """
        while n:
            batch = min(n, self.count[pallet])
            self.pick(pallet, batch)
            n -= batch
            if self.count[pallet] == 0:
                home = self.pos
                self.refill(pallet)
                self.walk_to(lambda c, home=home: c == home)

    # -- output ------------------------------------------------------------

    def solution_text(self) -> str:
        assert not self.open_orders, f"{len(self.open_orders)} orders left unfulfilled"
        return "\n".join(self.lines) + "\n"
