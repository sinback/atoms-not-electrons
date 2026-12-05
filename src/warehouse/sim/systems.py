"""The systems: the S in ECS (entity-component-system), one per phase of the referee's step.

A reminder of the three ECS terms, as `world.py` defines them:
- **Entities** are plain integer IDs: robot 0, 1, 2, ...; pallet 0, 1, 2, ...; order 0, 1, ...
- **Components** are the World's lists indexed by those IDs: a robot's position is
  `rx[r]`, `ry[r]`, its storage is `storage[r]`; a pallet's position is `px[p]`, `py[p]`,
  its stock is `count[p]`, its robot is `docked_to[p]`; an order's state is `fulfilled[o]`.
- **Systems** are plain functions that update components. Each system below changes the
  components of the entities that one kind of action touches, and nothing else.

The referee applies a legal timestep in a fixed order: undock, pick, dock, move, fulfill,
then refill (vendor/ti-testbench/README.md, "Each timestep"). So there is one system per
phase, and `step` validates the actions, then runs the six systems in that order:

| System | Entities it touches | Components it writes |
|---|---|---|
| `undock_system` | the robot, the pallet | `docked[r]`, `docked_to[p]` |
| `pick_system` | the robot, the pallet | `storage[r]`, `count[p]` |
| `dock_system` | the robot, the pallet | `docked[r]`, `docked_to[p]` |
| `move_system` | the robot, its pallets | `rx`, `ry`, `px`, `py`, `cell_robot`, `cell_pallet`, `lost` |
| `fulfill_system` | the robot, an order | `storage[r]`, `fulfilled[o]`, `open_orders` |
| `refill_system` | robots on the bottom row, their pallets | `count[p]` |

Every system trusts that `check_timestep` has already accepted the actions: none of them
re-checks anything, so calling a system directly with illegal actions corrupts the World.
Use `step`.

Solvers don't add systems here. They decide on actions first (however they like), then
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
    All old cells are cleared before any new cell is written. Otherwise, when one entity
    steps into a cell another is leaving, clearing the leaver's old cell would erase the
    newcomer's entry. The referee moves robots one at a time and loses a dragged pallet
    exactly this way (docs/notes/referee-loses-a-pallet.md).
    """
    moves = [a for a in actions if a.kind is ActionKind.MOVE]
    shifts = [(m.robot, m.target.x - world.rx[m.robot], m.target.y - world.ry[m.robot]) for m in moves]
    _track_lost_pallets(world, shifts)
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


def _track_lost_pallets(world: World, shifts: list[tuple[int, int, int]]) -> None:
    """Update `world.lost` the way the referee's cell lookup changes during these moves.

    The referee applies moves in file order, and for each dragged pallet deletes its old cell's
    entry, then adds its new one. So a pallet is lost when it arrives in a cell whose previous
    pallet leaves on a later line: that later delete erases the newcomer. Any other pallet
    that moves is found again, since its own move adds it back.
    """
    leaves_at: dict[int, int] = {}  # cell -> position in file order of the move that leaves it
    for i, (r, _dx, _dy) in enumerate(shifts):
        for p in world.docked[r]:
            leaves_at[world.cell(world.px[p], world.py[p])] = i
    for i, (r, dx, dy) in enumerate(shifts):
        for p in world.docked[r]:
            if leaves_at.get(world.cell(world.px[p] + dx, world.py[p] + dy), -1) > i:
                world.lost.add(p)
            else:
                world.lost.discard(p)


def fulfill_system(world: World, actions: Sequence[Action]) -> None:
    """Each fulfill completes the first unfulfilled order, in file order, that exactly matches.

    A matching order always remains: check_timestep has already rejected any timestep where
    more robots fulfill identical orders than remain (Rule.FULFILL_ORDER_TAKEN). The referee
    instead lets the extra fulfills silently do nothing.
    """
    for a in actions:
        if a.kind is ActionKind.FULFILL:
            world.fulfilled[world.open_orders[demand_key(world.storage[a.robot])].popleft()] = True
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
    """Advance one timestep. If the actions break a rule, report it and leave `world` unchanged."""
    # Like the referee, a timestep in which no robot acts skips every system, refill included.
    # That's unobservable: refills happen at the end of every timestep with an action, and
    # only actions can bring a robot to the replenishment row or take stock from a pallet.
    if not actions:
        world.tick += 1
        return StepResult(None, 0)
    violation = check_timestep(world, actions, allow_swaps)
    if violation:
        return StepResult(violation, 0)
    for phase in REFEREE_PHASES:
        phase(world, actions)
    world.tick += 1
    # check_timestep has guaranteed that every fulfill completes an order (FULFILL_ORDER_TAKEN).
    return StepResult(None, sum(a.kind is ActionKind.FULFILL for a in actions))
