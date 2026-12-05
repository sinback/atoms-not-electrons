"""Checking one timestep's actions against the rules.

Two layers, run in this order:

1. **The referee's rules**, in the referee's own order (vendor/ti-testbench/testbench.mjs,
   `stepTimestep`): each action against the start-of-timestep state, then conflicts between
   robots. Every such Rule carries the referee's error code (its `error B:`, `error Z:`, ...),
   so tests can check we reject exactly when, and for the same reason as, the referee.
2. **Strict rules** the referee doesn't enforce but PROJECT_INSTRUCTIONS.md implies (no two
   entities in one cell; a move's target must be free). These carry no referee code:
   - SWAP: two entities exchange cells, passing through each other (a head-on swap).
     `allow_swaps=True` lets two *robots* do this, as the referee does. It exists because
     sinback decided (see STORYTELLING.md) to use the referee's leniency for leaderboard
     submissions and to say so. A swap that involves a pallet is still rejected.
   - SHARED_LANDING: two moving entities end the timestep in the same cell (robot and
     dragged pallet, or two dragged pallets).
   - FULFILL_ORDER_TAKEN: more robots fulfill identical orders this timestep than such
     orders remain; the referee silently ignores the extras, wasting their tick.
   - ENTER_LOST_PALLET: a robot or dragged pallet moves onto a pallet the referee's cell
     lookup has lost (`World.lost`, docs/notes/referee-loses-a-pallet.md). The referee
     can't see it there, so it lets them share the cell.
   - UNDOCK_OFF_GRID: an undock aimed at a cell outside the grid. The referee never
     bounds-checks an undock's target, and its cell lookup can mistake some off-grid
     coordinates for a real pallet's cell (see `_referee_pallet_at`), so it accepts these.

Reading order: `Rule` (the vocabulary), `_check_action` (one action on its own),
`check_timestep` (conflicts between robots), `_check_strict` (our extra rules).

   Trains (an entity moving into a cell vacated in the same timestep, in a line or a loop)
   are allowed. They're how the real robots move.

Checks return a Violation instead of raising, so solvers can call them cheaply in loops.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

from warehouse.sim.actions import Action, ActionKind
from warehouse.sim.world import World, demand_key


class Rule(Enum):
    """A rule no timestep is permitted to break.

    Each carries a stable kebab-case code, plus the referee's code if it has one.
    """

    # Checked per action, against the start-of-timestep state.
    NO_SUCH_ROBOT = ("no-such-robot", "A")
    MOVE_NOT_ADJACENT = ("move-not-adjacent", "B")
    MOVE_OUT_OF_BOUNDS = ("move-out-of-bounds", "C")
    MOVE_INTO_PALLET = ("move-into-pallet", "E")
    PICK_NOT_ADJACENT = ("pick-not-adjacent", "I")
    PICK_NO_PALLET = ("pick-no-pallet", "K")
    PICK_EMPTY_PALLET = ("pick-empty-pallet", "AC")
    FULFILL_OUTSIDE_ZONE = ("fulfill-outside-zone", "L")
    FULFILL_EMPTY_STORAGE = ("fulfill-empty-storage", "AB")
    FULFILL_NO_MATCHING_ORDER = ("fulfill-no-matching-order", "M")
    DOCK_NOT_ADJACENT = ("dock-not-adjacent", "N")
    DOCK_NO_PALLET = ("dock-no-pallet", "P")
    DOCK_ALREADY_DOCKED = ("dock-already-docked", "Q")
    # The referee also has error S, "already has 4 docked pallets", which can never fire:
    # docked pallets keep their offset, so 4 of them fill every adjacent cell, and any dock
    # target is then the robot's own pallet, which fails Q first. We leave it out.
    UNDOCK_NO_PALLET = ("undock-no-pallet", "U")
    UNDOCK_NOT_OWN_PALLET = ("undock-not-own-pallet", "V")
    # Conflicts between robots in the same timestep.
    MOVE_SAME_TARGET = ("move-same-target", "Y")
    MOVE_INTO_STATIONARY_ROBOT = ("move-into-stationary-robot", "Z")
    DOCK_SAME_PALLET = ("dock-same-pallet", "X")
    PICKS_EXCEED_STOCK = ("picks-exceed-stock", "AC")
    DRAGGED_PALLET_OUT_OF_BOUNDS = ("dragged-pallet-out-of-bounds", "F")
    DRAGGED_PALLET_HITS_ROBOT = ("dragged-pallet-hits-robot", "G")
    DRAGGED_PALLET_HITS_PALLET = ("dragged-pallet-hits-pallet", "H")
    # Strict-only: the referee accepts these.
    # TODO: a later PR turns off the no-swaps rule; when it lands, update the SWAP
    # part of this module's docstring.
    SWAP = ("swap", None)
    SHARED_LANDING = ("shared-landing", None)
    ENTER_LOST_PALLET = ("enter-lost-pallet", None)
    FULFILL_ORDER_TAKEN = ("fulfill-order-taken", None)
    UNDOCK_OFF_GRID = ("undock-off-grid", None)

    def __init__(self, code: str, referee: str | None) -> None:
        self.code = code
        self.referee = referee


@dataclass(frozen=True, slots=True)
class Violation:
    rule: Rule
    timestep: int
    robot: int
    message: str

    def render(self) -> str:
        referee = f" (testbench: error {self.rule.referee})" if self.rule.referee else " (strict rule)"
        return (
            f"timestep {self.timestep}: robot {self.robot}: error[{self.rule.code}]: {self.message}{referee}"
        )


def _adjacent(x0: int, y0: int, x1: int, y1: int) -> bool:
    return abs(x0 - x1) + abs(y0 - y1) == 1


def _referee_pallet_at(world: World, x: int, y: int) -> int:
    """The pallet the referee finds at (x, y), or -1. Every referee rule looks pallets up here.

    It differs from `World.pallet_at` in two ways, both to keep our verdicts in step with
    the referee's:
    - **A lost pallet isn't found.** See `World.lost`; `_check_strict` rejects moving onto one.
    - **Off-grid coordinates can alias a real cell.** The referee indexes pallets by the
      single number `100 * y + x` and never checks that an undock's target is on the grid,
      so `undock 104 4` gives 100 * 4 + 104 = 504, the key of cell (4, 5), and undocks the
      pallet there. Every other action is bounds- or adjacency-checked first, which rules
      this out on a 60-wide grid. `_check_strict` rejects the off-grid target itself.
    """
    key = 100 * y + x
    p = world.pallet_at(key % 100, key // 100)
    return -1 if p in world.lost else p


def _check_action(world: World, a: Action, vacating: set[int]) -> tuple[Rule, str] | None:
    """One action against the start-of-timestep state, as if no other robot were acting.

    `vacating` holds the cells of pallets that a moving robot is dragging away this timestep:
    the referee lets a robot move into such a cell.
    """
    r = a.robot
    if not 0 <= r < world.robot_count:
        return Rule.NO_SUCH_ROBOT, f"robot {r} doesn't exist"
    x, y = a.target
    rx, ry = world.rx[r], world.ry[r]
    p = _referee_pallet_at(world, x, y)
    match a.kind:
        case ActionKind.MOVE:
            if not _adjacent(rx, ry, x, y):
                return Rule.MOVE_NOT_ADJACENT, f"can't move from ({rx}, {ry}) to non-adjacent ({x}, {y})"
            if not world.in_bounds(x, y):
                return Rule.MOVE_OUT_OF_BOUNDS, f"can't move off the grid to ({x}, {y})"
            if p >= 0 and world.docked_to[p] != r and world.cell(x, y) not in vacating:
                return Rule.MOVE_INTO_PALLET, f"can't move into ({x}, {y}): pallet {p} is there"
        case ActionKind.PICK:
            if not _adjacent(rx, ry, x, y):
                return Rule.PICK_NOT_ADJACENT, f"can't pick from non-adjacent ({x}, {y})"
            if p < 0:
                return Rule.PICK_NO_PALLET, f"no pallet at ({x}, {y}) to pick from"
            if world.count[p] <= 0:
                return Rule.PICK_EMPTY_PALLET, f"pallet {p} (SKU {world.sku[p]}) at ({x}, {y}) is empty"
        case ActionKind.FULFILL:  # its target is ignored
            if ry != world.grid.fulfillment_row:
                return Rule.FULFILL_OUTSIDE_ZONE, f"must be on y={world.grid.fulfillment_row} to fulfill"
            if not world.storage[r]:
                return Rule.FULFILL_EMPTY_STORAGE, "storage is empty"
            if world.matching_order(r) < 0:
                return Rule.FULFILL_NO_MATCHING_ORDER, "storage doesn't exactly match any unfulfilled order"
        case ActionKind.DOCK:
            if not _adjacent(rx, ry, x, y):
                return Rule.DOCK_NOT_ADJACENT, f"can't dock non-adjacent ({x}, {y})"
            if p < 0:
                return Rule.DOCK_NO_PALLET, f"no pallet at ({x}, {y}) to dock"
            if world.docked_to[p] is not None:
                return Rule.DOCK_ALREADY_DOCKED, f"pallet {p} is already docked to robot {world.docked_to[p]}"
        case ActionKind.UNDOCK:  # no adjacency check: a docked pallet is always adjacent
            if p < 0:
                return Rule.UNDOCK_NO_PALLET, f"no pallet at ({x}, {y}) to undock"
            if world.docked_to[p] != r:
                return Rule.UNDOCK_NOT_OWN_PALLET, f"pallet {p} isn't docked to this robot"
    return None


def check_timestep(world: World, actions: Sequence[Action], allow_swaps: bool = False) -> Violation | None:
    """The first rule these actions break, or None if the timestep is legal. Doesn't change `world`."""
    if not actions:
        return None
    t = world.tick

    def violation(robot: int, rule: Rule, message: str) -> Violation:
        return Violation(rule, t, robot, message)

    moves = [a for a in actions if a.kind is ActionKind.MOVE]
    moving = {m.robot for m in moves}
    # Cells of pallets dragged by a moving robot: the referee treats them as being vacated.
    vacating = {
        world.cell(world.px[p], world.py[p])
        for m in moves
        if 0 <= m.robot < world.robot_count
        for p in world.docked[m.robot]
    }

    # 1. Each action against the start-of-timestep state.
    for a in actions:
        found = _check_action(world, a, vacating)
        if found:
            return violation(a.robot, *found)

    # 2. Robots moving into the same cell, or into a robot that isn't moving.
    targets: dict[tuple[int, int], int] = {}
    for m in moves:
        if m.target in targets:
            return violation(
                m.robot, Rule.MOVE_SAME_TARGET, f"robot {targets[m.target]} is also moving to {m.target}"
            )
        targets[m.target] = m.robot
    for m in moves:
        occupant = world.robot_at(*m.target)
        if occupant >= 0 and occupant not in moving:
            return violation(
                m.robot, Rule.MOVE_INTO_STATIONARY_ROBOT, f"robot {occupant} stays at {m.target}"
            )

    # 3. Two robots docking one pallet.
    docking: dict[tuple[int, int], int] = {}
    for a in actions:
        if a.kind is ActionKind.DOCK:
            if a.target in docking:
                return violation(
                    a.robot, Rule.DOCK_SAME_PALLET, f"robot {docking[a.target]} is also docking it"
                )
            docking[a.target] = a.robot

    # 4. Picks that together take more than a pallet holds.
    picks = Counter(_referee_pallet_at(world, *a.target) for a in actions if a.kind is ActionKind.PICK)
    for p, n in picks.items():
        if n > 1 and world.count[p] < n:
            pickers = [
                a.robot
                for a in actions
                if a.kind is ActionKind.PICK and _referee_pallet_at(world, *a.target) == p
            ]
            # Blame the first pick the stock can't serve, in file order. That matches errors X and
            # Y, which name the second robot, and FULFILL_ORDER_TAKEN.
            return violation(
                pickers[world.count[p]],
                Rule.PICKS_EXCEED_STOCK,
                f"{n} picks from pallet {p}, which holds {world.count[p]}",
            )

    # 5. Where dragged pallets land.
    for m in moves:
        r = m.robot
        dx, dy = m.target.x - world.rx[r], m.target.y - world.ry[r]
        for p in world.docked[r]:
            x, y = world.px[p] + dx, world.py[p] + dy
            if not world.in_bounds(x, y):
                return violation(
                    r, Rule.DRAGGED_PALLET_OUT_OF_BOUNDS, f"pallet {p} would leave the grid at ({x}, {y})"
                )
            other = world.robot_at(x, y)
            if other >= 0 and other != r and other not in moving:
                return violation(
                    r, Rule.DRAGGED_PALLET_HITS_ROBOT, f"pallet {p} would hit robot {other} at ({x}, {y})"
                )
            q = _referee_pallet_at(world, x, y)
            if q >= 0 and world.docked_to[q] != r and world.cell(x, y) not in vacating:
                return violation(
                    r, Rule.DRAGGED_PALLET_HITS_PALLET, f"pallet {p} would hit pallet {q} at ({x}, {y})"
                )

    return _check_strict(world, actions, moves, violation, allow_swaps)


def _check_strict(
    world: World,
    actions: Sequence[Action],
    moves: list[Action],
    violation: Callable[[int, Rule, str], Violation],
    allow_swaps: bool,
) -> Violation | None:
    """Rules the referee doesn't enforce. Runs only after every referee rule has passed."""
    for a in actions:
        if a.kind is ActionKind.UNDOCK and not world.in_bounds(*a.target):
            return violation(
                a.robot, Rule.UNDOCK_OFF_GRID, f"can't undock at {a.target}: it's outside the grid"
            )

    # Every moving entity: (kind, id, robot responsible, from-cell, to-cell).
    movers: list[tuple[str, int, int, int, int]] = []
    for m in moves:
        r = m.robot
        dx, dy = m.target.x - world.rx[r], m.target.y - world.ry[r]
        movers.append(("robot", r, r, world.cell(world.rx[r], world.ry[r]), world.cell(*m.target)))
        for p in world.docked[r]:
            src = world.cell(world.px[p], world.py[p])
            movers.append(("pallet", p, r, src, world.cell(world.px[p] + dx, world.py[p] + dy)))

    # Two movers ending in one cell. (A mover ending on something that stays put was
    # already caught by the referee's rules E, G, H and Z.)
    landed: dict[int, tuple[str, int]] = {}
    for kind, ident, robot, _src, dst in movers:
        if dst in landed:
            other_kind, other_id = landed[dst]
            where = f"({dst % world.grid.width}, {dst // world.grid.width})"
            return violation(
                robot,
                Rule.SHARED_LANDING,
                f"{kind} {ident} and {other_kind} {other_id} would both end up at {where}",
            )
        landed[dst] = (kind, ident)

    # Two movers trading cells. A train is fine: there the mover ahead goes somewhere else.
    leaving = {src: (kind, ident, dst) for kind, ident, _robot, src, dst in movers}
    for kind, ident, robot, src, dst in movers:
        partner = leaving.get(dst)
        if partner and partner[2] == src:
            if allow_swaps and kind == partner[0] == "robot":
                continue  # the caller has chosen to accept what the referee accepts
            return violation(
                robot,
                Rule.SWAP,
                f"{kind} {ident} and {partner[0]} {partner[1]} would pass through each other",
            )

    # Moving onto a pallet the referee has lost, unless that pallet is itself moving away.
    for kind, ident, robot, _src, dst in movers:
        q = world.cell_pallet[dst]
        if q in world.lost and dst not in leaving:
            where = f"({dst % world.grid.width}, {dst // world.grid.width})"
            return violation(
                robot,
                Rule.ENTER_LOST_PALLET,
                f"{kind} {ident} would move onto pallet {q} at {where}, which the referee has lost track of",
            )

    # More robots fulfilling identical orders than such orders remain: the extras would do nothing.
    wanted = Counter(demand_key(world.storage[a.robot]) for a in actions if a.kind is ActionKind.FULFILL)
    for key, n in wanted.items():
        available = len(world.open_orders.get(key, ()))
        if n > available:
            robot = [
                a.robot
                for a in actions
                if a.kind is ActionKind.FULFILL and demand_key(world.storage[a.robot]) == key
            ]
            return violation(
                robot[available],
                Rule.FULFILL_ORDER_TAKEN,
                f"{n} robots fulfill identical orders this timestep, but only {available} remain",
            )
    return None
