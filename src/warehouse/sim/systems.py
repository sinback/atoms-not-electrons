"""The per-timestep pipeline: one system per phase of the referee's step.

The referee applies a legal timestep in a fixed order: undock, pick, dock, move, fulfill,
then refill (vendor/ti-testbench/README.md, "Each timestep"). Each phase here is a system:
a function over the World's component arrays. `step` validates, then runs them in order.

Every system assumes `check_timestep` has already accepted the actions: none of them
re-checks anything, so calling one directly with illegal actions corrupts the World.
Use `step`.

Solvers don't add phases here. They decide on actions first (however they like), then
call `step` with them (docs/design/advertisements.md, section 3).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from warehouse.sim.actions import Action, ActionKind
from warehouse.sim.rules import Violation, check_timestep
from warehouse.sim.world import World, demand_key


def undock_system(world: World, actions: Sequence[Action]) -> None:
    for a in actions:
        if a.kind is ActionKind.UNDOCK:
            p = world.pallet_at(*a.target)
            world.docked_to[p] = None
            world.docked[a.robot].remove(p)


def pick_system(world: World, actions: Sequence[Action]) -> None:
    for a in actions:
        if a.kind is ActionKind.PICK:
            p = world.pallet_at(*a.target)
            world.count[p] -= 1
            world.storage[a.robot][world.sku[p]] += 1


def dock_system(world: World, actions: Sequence[Action]) -> None:
    for a in actions:
        if a.kind is ActionKind.DOCK:
            p = world.pallet_at(*a.target)
            world.docked_to[p] = a.robot
            world.docked[a.robot].append(p)


def move_system(world: World, actions: Sequence[Action]) -> None:
    """Move robots and their docked pallets. Two passes (vacate, then occupy), so trains work.

    This is the one place that must keep both copies of "where things are" in step: the
    coordinate lists (rx/ry, px/py) and the occupancy grids (cell_robot, cell_pallet).
    Clearing every mover's old cell before writing any new one means a robot stepping into
    the cell another is leaving doesn't get erased by it.
    """
    moves = [a for a in actions if a.kind is ActionKind.MOVE]
    shifts = [(a.robot, a.target.x - world.rx[a.robot], a.target.y - world.ry[a.robot]) for a in moves]
    for r, _dx, _dy in shifts:
        world.cell_robot[world.cell(world.rx[r], world.ry[r])] = -1
        for p in world.docked[r]:
            world.cell_pallet[world.cell(world.px[p], world.py[p])] = -1
    for r, dx, dy in shifts:
        world.rx[r] += dx
        world.ry[r] += dy
        world.cell_robot[world.cell(world.rx[r], world.ry[r])] = r
        for p in world.docked[r]:
            world.px[p] += dx
            world.py[p] += dy
            world.cell_pallet[world.cell(world.px[p], world.py[p])] = p


def fulfill_system(world: World, actions: Sequence[Action]) -> None:
    """Each fulfill completes the first unfulfilled order, in file order, that exactly matches.

    A matching order always remains: check_timestep has already rejected any timestep where
    more robots fulfill identical orders than remain (Rule.FULFILL_ORDER_TAKEN). The referee
    instead lets the extra fulfills silently do nothing.
    """
    for a in actions:
        if a.kind is ActionKind.FULFILL:
            world.fulfilled[world.open_orders[demand_key(world.storage[a.robot])].popleft()] = True
            world.fulfilled_count += 1
            world.storage[a.robot].clear()


def refill_system(world: World, actions: Sequence[Action]) -> None:
    """Every robot standing on the replenishment row refills all its docked pallets."""
    for r in range(world.robot_count):
        if world.ry[r] == world.grid.replenishment_row:
            for p in world.docked[r]:
                world.count[p] = world.max_count[p]


# The referee's order. It matters: a pick sees stock before this timestep's refill, a pallet
# undocked now is left behind by this timestep's move, and one docked now comes along.
REFEREE_PHASES = (
    undock_system,
    pick_system,
    dock_system,
    move_system,
    fulfill_system,
    refill_system,
)


@dataclass(frozen=True, slots=True)
class StepResult:
    violation: Violation | None
    fulfilled: int  # orders fulfilled this timestep


def step(world: World, actions: Sequence[Action], allow_swaps: bool = False) -> StepResult:
    """Advance one timestep. If the actions break a rule, report it and leave `world` unchanged.

    Like the referee, a timestep in which no robot acts skips every phase, refill included.
    That's unobservable: refills happen at the end of every timestep with an action, and only
    actions can bring a robot to the replenishment row or take stock from a docked pallet.
    """
    if not actions:
        world.tick += 1
        return StepResult(None, 0)
    violation = check_timestep(world, actions, allow_swaps)
    if violation:
        return StepResult(violation, 0)
    before = world.fulfilled_count
    for phase in REFEREE_PHASES:
        phase(world, actions)
    world.tick += 1
    return StepResult(None, world.fulfilled_count - before)
