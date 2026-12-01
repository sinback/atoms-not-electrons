"""Live warehouse state, laid out as ECS (entity-component-system, a pattern from game development).

Entities are plain integers: robot, pallet and order IDs, the same ones the Worklist
uses. Components are parallel arrays indexed by those IDs (docs/design/advertisements.md,
section 3, without a framework). Systems (`systems.py`) are functions that loop over
them, once per tick.

Unlike the frozen Worklist, a World is mutable by design: it *is* the state that changes
every tick. Solvers that want to look ahead take a `copy()`.

Three facts are stored twice, once per direction of lookup. Both copies must always agree;
only the systems write them, and tests/test_sim_differential.py checks the agreement after
every accepted timestep.

| Fact | Asked from the entity | Asked from the other side |
|---|---|---|
| where a robot is | `rx[r]`, `ry[r]` | `cell_robot[cell]` |
| where a pallet is | `px[p]`, `py[p]` | `cell_pallet[cell]` |
| who has docked what | `docked[r]` (pallet IDs) | `docked_to[p]` (robot ID or None) |

Likewise `open_orders` and `fulfilled_count` are derived from `fulfilled`, kept so that
"which order does this storage match?" and "are we done?" don't scan 1,000 orders.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass

from warehouse.model import Grid, Worklist

DemandKey = tuple[tuple[int, int], ...]
"""An order's demand as sorted (sku, quantity) pairs: storage matches an order iff the keys are equal."""


def demand_key(items: Counter[int]) -> DemandKey:
    return tuple(sorted((sku, n) for sku, n in items.items() if n))


@dataclass(eq=False)
class World:
    grid: Grid
    tick: int
    # robots
    rx: list[int]
    ry: list[int]
    storage: list[Counter[int]]
    docked: list[list[int]]  # pallet IDs, in docking order
    # pallets
    px: list[int]
    py: list[int]
    sku: list[int]
    count: list[int]
    max_count: list[int]
    docked_to: list[int | None]
    # orders: "first unfulfilled order in file order that exactly matches" is an O(1) lookup
    fulfilled: list[bool]
    open_orders: dict[DemandKey, deque[int]]
    fulfilled_count: int
    # occupancy, indexed by y * width + x; -1 = empty
    cell_robot: list[int]
    cell_pallet: list[int]

    @classmethod
    def from_worklist(cls, wl: Worklist, grid: Grid | None = None) -> World:
        grid = grid or Grid()
        cells = grid.width * grid.height
        world = cls(
            grid=grid,
            tick=0,
            rx=[r.position.x for r in wl.robots],
            ry=[r.position.y for r in wl.robots],
            storage=[Counter() for _ in wl.robots],
            docked=[[] for _ in wl.robots],
            px=[p.position.x for p in wl.pallets],
            py=[p.position.y for p in wl.pallets],
            sku=[p.sku for p in wl.pallets],
            count=[wl.sku_capacities[p.sku] for p in wl.pallets],
            max_count=[wl.sku_capacities[p.sku] for p in wl.pallets],
            docked_to=[None for _ in wl.pallets],
            fulfilled=[False for _ in wl.orders],
            open_orders={},
            fulfilled_count=0,
            cell_robot=[-1] * cells,
            cell_pallet=[-1] * cells,
        )
        for order in wl.orders:
            world.open_orders.setdefault(demand_key(Counter(order.demand)), deque()).append(order.id)
        for r in range(world.robot_count):
            world.cell_robot[world.cell(world.rx[r], world.ry[r])] = r
        for p in range(world.pallet_count):
            world.cell_pallet[world.cell(world.px[p], world.py[p])] = p
        return world

    def copy(self) -> World:
        return World(
            grid=self.grid,
            tick=self.tick,
            rx=list(self.rx),
            ry=list(self.ry),
            storage=[Counter(s) for s in self.storage],
            docked=[list(d) for d in self.docked],
            px=list(self.px),
            py=list(self.py),
            sku=list(self.sku),
            count=list(self.count),
            max_count=list(self.max_count),
            docked_to=list(self.docked_to),
            fulfilled=list(self.fulfilled),
            open_orders={k: deque(v) for k, v in self.open_orders.items()},
            fulfilled_count=self.fulfilled_count,
            cell_robot=list(self.cell_robot),
            cell_pallet=list(self.cell_pallet),
        )

    @property
    def robot_count(self) -> int:
        return len(self.rx)

    @property
    def pallet_count(self) -> int:
        return len(self.px)

    @property
    def order_count(self) -> int:
        return len(self.fulfilled)

    def cell(self, x: int, y: int) -> int:
        return y * self.grid.width + x

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.grid.width and 0 <= y < self.grid.height

    def robot_at(self, x: int, y: int) -> int:
        """Robot ID at (x, y), or -1. Off-grid cells are empty."""
        return self.cell_robot[self.cell(x, y)] if self.in_bounds(x, y) else -1

    def pallet_at(self, x: int, y: int) -> int:
        """Pallet ID at (x, y), or -1. Off-grid cells are empty."""
        return self.cell_pallet[self.cell(x, y)] if self.in_bounds(x, y) else -1

    def matching_order(self, robot: int) -> int:
        """The first unfulfilled order, in file order, that the robot's storage exactly matches; or -1."""
        queue = self.open_orders.get(demand_key(self.storage[robot]))
        return queue[0] if queue else -1

    @property
    def completed(self) -> bool:
        return self.fulfilled_count == self.order_count
