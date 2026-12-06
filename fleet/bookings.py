"""Bookings: how several robots plan without colliding.

Every robot plans a *chain* (a run of consecutive timesteps: walk here, dock that, pick
three) and commits it. Committing books every cell the robot, and any pallet it drags,
will occupy at every timestep of the chain. Robots that plan later route around those
bookings. Nothing is ever re-planned, so there's nothing to coordinate: first to book wins.

Three kinds of occupancy block a cell:
- a booking: a committed chain has someone there at that timestep;
- a resting robot: after its last committed chain, a robot is assumed to stay put forever
  (until it commits its next chain);
- a resting pallet: from when it's set down until some chain docks and moves it.

Timing: "state t" is where everything is before the actions of timestep t. An action at
timestep t leads to state t + 1.

This is planning bookkeeping, not a validator: the referee decides whether the output is legal.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

Cell = tuple[int, int]
INF = 10**9
WIDTH, HEIGHT = 60, 40
STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))
PATIENCE = 64  # a walk gives up at once if its goal is booked this many timesteps past the earliest arrival
DETOUR = 12  # how far beyond the shortest route a walk may wander around something in its way


@dataclass
class PalletRest:
    pallet: int
    start: int  # first state it rests here
    end: int = INF  # last state it rests here (the timestep it is docked to be moved)


@dataclass
class Fleet:
    """The bookings of every robot and pallet, and the actions committed so far.

    A solver owns one `Fleet`. The solver, not this class, implements
    `fleet.checkpoint.Checkpointable`: that contract is about a whole run (its clock `now`,
    whether it has finished, its score, how to nudge it), and the fleet knows none of that.
    It doesn't even keep a clock: `now` belongs to the solver.

    Saving a run is split in two. The solver's `snapshot` deep-copies its own state and hands
    the bookings to `Fleet.snapshot(now)`; its `restore` does the reverse with `Fleet.restore`.
    The fleet saves itself because only it knows which of its tables a snapshot can share
    instead of copying: bookings too old to matter are dropped, actions are frozen into chunks
    every later snapshot shares, and distance fields never change once made. That is most of
    the state, and it is what keeps a checkpoint cheap. Any solver built on `Fleet` gets it by
    calling these two methods.

    (`Chain.snapshot` is unrelated: it undoes steps within one chain still being planned.)
    """

    robot_cell: list[Cell]  # where each robot rests after its committed chains
    free_at: list[int]  # the first timestep each robot has no committed action
    pallet_cell: list[Cell]  # where each pallet rests after all committed chains
    # (x, y, state) -> the robot whose body is there, or ~robot for a pallet that robot drags
    bookings: dict[tuple[int, int, int], int] = field(default_factory=dict)
    last_booking: dict[Cell, int] = field(default_factory=dict)  # cell -> latest booked state
    rests: dict[Cell, list[PalletRest]] = field(default_factory=dict)
    carrying: dict[int, list[tuple[int, Cell]]] = field(default_factory=dict)  # robot -> [(pallet, offset)]
    actions: list[tuple[int, int, str, int, int]] = field(default_factory=list)
    searches: int = 0
    allow_swaps: bool = False  # see Chain._can_be_at
    shelf: frozenset[Cell] | None = None  # every slot, once the shelf is built (see Chain._distances)
    fields: dict[frozenset[Cell], dict[Cell, int]] = field(default_factory=dict)
    cutoff: int | None = None  # the run ended here: later actions were booked but never happen

    def __post_init__(self) -> None:
        # Actions taken before the latest snapshot, in chunks that are never changed again, so
        # that snapshots can share them. `actions` holds only what has been added since.
        self.earlier: tuple[tuple[tuple[int, int, str, int, int], ...], ...] = ()
        self.robot_rest: dict[Cell, tuple[int, int]] = {c: (r, 0) for r, c in enumerate(self.robot_cell)}
        for p, c in enumerate(self.pallet_cell):
            self.rests[c] = [PalletRest(p, 0)]

    def trade_places(self, a: int, b: int, now: int) -> bool:
        """Two idle, adjacent robots swap cells in timestep `now`. False if that isn't possible.

        This is the head-on swap the referee accepts (vendor/ti-testbench/README.md, gap 1), used
        deliberately: in a one-cell-wide lane it is the only way one robot gets past another.
        """
        ca, cb = self.robot_cell[a], self.robot_cell[b]
        if not self.allow_swaps or abs(ca[0] - cb[0]) + abs(ca[1] - cb[1]) != 1:
            return False
        if self.free_at[a] > now or self.free_at[b] > now or a in self.carrying or b in self.carrying:
            return False
        for cell in (ca, cb):  # nobody else may be booked onto either cell from now on
            if self.last_booking.get(cell, -1) > now:
                return False
        for robot, start, end in ((a, ca, cb), (b, cb, ca)):
            self.bookings[(start[0], start[1], now)] = robot
            self.bookings[(end[0], end[1], now + 1)] = robot
            self.robot_cell[robot] = end
            self.free_at[robot] = now + 1
            self.actions.append((now, robot, "move", end[0], end[1]))
        self.last_booking[ca] = self.last_booking[cb] = now + 1
        self.robot_rest[cb] = (a, now + 1)
        self.robot_rest[ca] = (b, now + 1)
        return True

    def solution_text(self) -> str:
        return "".join(f"{t} {r} {kind} {x} {y}\n" for t, r, kind, x, y in sorted(self.done_actions()))

    def done_actions(self) -> list[tuple[int, int, str, int, int]]:
        """The actions that are part of the solution: those before `cutoff`, if the run has ended."""
        every = [a for chunk in (*self.earlier, self.actions) for a in chunk]
        return every if self.cutoff is None else [a for a in every if a[0] < self.cutoff]

    # -- checkpoints (see fleet/checkpoint.py) -----------------------------------------

    def snapshot(self, now: int) -> dict:
        """Everything needed to come back to this moment, as it is at timestep `now`.

        Called from the solver's own `snapshot`, which passes its clock as `now` (see the class
        docstring for why the work is split).

        Bookings for states before `now - 1` are left out: nothing planned from `now` on reads
        them, and they are most of the table. The actions so far are frozen into a chunk that
        this snapshot and later ones share. The cached distance fields are never changed once
        made, so they are shared too.
        """
        self.earlier, self.actions = (*self.earlier, tuple(self.actions)), []
        return {
            "robot_cell": list(self.robot_cell),
            "free_at": list(self.free_at),
            "pallet_cell": list(self.pallet_cell),
            "bookings": {key: who for key, who in self.bookings.items() if key[2] >= now - 1},
            "last_booking": dict(self.last_booking),
            "rests": {c: [PalletRest(r.pallet, r.start, r.end) for r in rs] for c, rs in self.rests.items()},
            "robot_rest": dict(self.robot_rest),
            "carrying": {robot: list(held) for robot, held in self.carrying.items()},
            "actions": self.earlier,
            "searches": self.searches,
            "shelf": self.shelf,
            "fields": dict(self.fields),
            "cutoff": self.cutoff,
        }

    def restore(self, snap: dict) -> None:
        """Go back to a snapshot; called from the solver's own `restore`.

        It is copied again, so one snapshot can be restored many times.
        """
        self.robot_cell = list(snap["robot_cell"])
        self.free_at = list(snap["free_at"])
        self.pallet_cell = list(snap["pallet_cell"])
        self.bookings = dict(snap["bookings"])
        self.last_booking = dict(snap["last_booking"])
        self.rests = {
            c: [PalletRest(r.pallet, r.start, r.end) for r in rs] for c, rs in snap["rests"].items()
        }
        self.robot_rest = dict(snap["robot_rest"])
        self.carrying = {robot: list(held) for robot, held in snap["carrying"].items()}
        self.earlier, self.actions = snap["actions"], []
        self.searches = snap["searches"]
        self.shelf = snap["shelf"]
        self.fields = dict(snap["fields"])
        self.cutoff = snap["cutoff"]


class NoPlan(Exception):
    """This chain can't be planned right now. Try something else, or try again later."""


class Chain:
    """A run of consecutive timesteps for one robot, planned against the fleet's bookings."""

    def __init__(self, fleet: Fleet, robot: int, start: int) -> None:
        assert start >= fleet.free_at[robot]
        self.fleet = fleet
        self.robot = robot
        self.start = start
        self.t = start
        self.pos = fleet.robot_cell[robot]
        self.carry: list[tuple[int, Cell]] = list(fleet.carrying.get(robot, ()))  # docked: (pallet, offset)
        self.states: list[tuple[int, Cell, list[Cell]]] = []  # (state, robot cell, dragged pallet cells)
        self.acts: list[tuple[int, str, Cell]] = []
        self.lifted: dict[int, int] = {}  # pallet -> the timestep it was docked
        self.set_down: dict[int, tuple[Cell, int]] = {}  # pallet -> (cell, first state resting there)
        self.paused: list[tuple[Cell, int, int]] = []  # a pallet set down and re-docked: (cell, from, to)
        self.on_commit: list[Callable[[], None]] = []
        for pallet, _ in self.carry:
            self.lifted[pallet] = start

    # -- what blocks a cell --------------------------------------------------

    def _blocked(self, cell: Cell, state: int) -> bool:
        x, y = cell
        if not (0 <= x < WIDTH and 0 <= y < HEIGHT):
            return True
        f = self.fleet
        booked = f.bookings.get((x, y, state))
        if booked is not None and booked != self.robot and booked != ~self.robot:
            return True
        rest = f.robot_rest.get(cell)
        if rest and rest[0] != self.robot and state >= rest[1]:
            return True
        for pr in f.rests.get(cell, ()):
            if pr.start <= state <= pr.end and pr.pallet not in self.lifted:
                return True
        return any(c == cell and since <= state for c, since in self.set_down.values())

    def _shape(self, pos: Cell) -> list[Cell]:
        """The robot's cell, then the cell of each pallet docked to it."""
        return [pos, *((pos[0] + dx, pos[1] + dy) for _, (dx, dy) in self.carry)]

    def _can_be_at(self, pos: Cell, state: int, came_from: Cell) -> bool:
        """The robot (and its pallet) may be at `pos` in `state`, having been at `came_from` before.

        A cell entered this timestep must also have been empty in the previous state. That
        rules out swapping places with, or tailgating, anything else that moves.

        With `Fleet.allow_swaps`, the robot itself (not a pallet it drags) may enter a cell that
        another robot's body is leaving in this same timestep. That covers following a robot,
        which the rules allow, and trading places with one head-on, which the referee accepts
        but PROJECT_INSTRUCTIONS.md arguably forbids (vendor/ti-testbench/README.md, gap 1).
        """
        own = self._shape(came_from)
        for i, cell in enumerate(self._shape(pos)):
            if self._blocked(cell, state):
                return False
            if cell not in own and self._blocked(cell, state - 1):
                leaving = self.fleet.bookings.get((cell[0], cell[1], state - 1), -1)
                if not (i == 0 and self.fleet.allow_swaps and leaving >= 0 and leaving != self.robot):
                    return False
        return True

    def _safe_forever(self, pos: Cell, state: int) -> bool:
        """Nothing committed will ever need these cells after `state`: a place to end a chain."""
        f = self.fleet
        for cell in self._shape(pos):
            if f.last_booking.get(cell, -1) > state:
                return False
            rest = f.robot_rest.get(cell)
            if rest and rest[0] != self.robot:
                return False
            if any(pr.end >= state and pr.pallet not in self.lifted for pr in f.rests.get(cell, ())):
                return False
        return True

    def can_stay(self, ticks: int, forever: bool = False) -> bool:
        for k in range(1, ticks + 1):
            if not self._can_be_at(self.pos, self.t + k, self.pos):
                return False
        return not forever or self._safe_forever(self.pos, self.t + ticks)

    # -- building the chain --------------------------------------------------

    def _advance(self, pos: Cell) -> None:
        self.t += 1
        self.pos = pos
        self.states.append((self.t, pos, self._shape(pos)[1:]))

    def wait(self, ticks: int = 1) -> None:
        for _ in range(ticks):
            if not self._can_be_at(self.pos, self.t + 1, self.pos):
                raise NoPlan("can't wait here")
            self._advance(self.pos)

    def wait_until(self, t: int) -> None:
        self.wait(max(0, t - self.t))

    def act(self, kind: str, target: Cell) -> None:
        """A non-move action: the robot stays where it is for this timestep."""
        if not self._can_be_at(self.pos, self.t + 1, self.pos):
            raise NoPlan(f"can't stay to {kind}")
        self.acts.append((self.t, kind, target))
        self._advance(self.pos)

    def dock(self, pallet: int) -> None:
        cell = self.set_down[pallet][0] if pallet in self.set_down else self.fleet.pallet_cell[pallet]
        offset = (cell[0] - self.pos[0], cell[1] - self.pos[1])
        assert abs(offset[0]) + abs(offset[1]) == 1 and all(o != offset for _, o in self.carry)
        self.act("dock", cell)
        self.lifted.setdefault(pallet, self.t - 1)
        if pallet in self.set_down:
            since = self.set_down.pop(pallet)[1]
            # While it stood there, nobody else's booked path may have crossed its cell.
            if any(self._blocked(cell, state) for state in range(since, self.t + 1)):
                raise NoPlan("the pallet was set down in someone's way")
            self.paused.append((cell, since, self.t - 1))
        self.carry.append((pallet, offset))
        self.states[-1] = (self.t, self.pos, self._shape(self.pos)[1:])

    def undock(self, pallet: int | None = None) -> int:
        """Undock `pallet` (or the only docked pallet) and leave it where it is."""
        if pallet is None:
            assert len(self.carry) == 1
            pallet = self.carry[0][0]
        dx, dy = next(o for p, o in self.carry if p == pallet)
        cell = (self.pos[0] + dx, self.pos[1] + dy)
        self.act("undock", cell)
        self.carry = [(p, o) for p, o in self.carry if p != pallet]
        self.set_down[pallet] = (cell, self.t)
        return pallet

    def snapshot(self) -> tuple:
        """Everything needed to undo the steps added after this point (see `restore`)."""
        return (
            self.t,
            self.pos,
            list(self.carry),
            len(self.states),
            len(self.acts),
            dict(self.lifted),
            dict(self.set_down),
            len(self.paused),
            len(self.on_commit),
        )

    def restore(self, snap: tuple) -> None:
        """Drop every step added since `snapshot`: for trying an optional detour that may not plan."""
        self.t, self.pos, carry, states, acts, lifted, set_down, paused, on_commit = snap
        self.carry = list(carry)
        del self.states[states:], self.acts[acts:], self.paused[paused:], self.on_commit[on_commit:]
        self.lifted, self.set_down = dict(lifted), dict(set_down)

    def leave_here(self, pallet: int) -> None:
        """Undock `pallet` for good, mid-chain. NoPlan if anyone is booked through its cell later.

        A chain's last stop is checked by `walk(forever=True)`. This is the same check for a
        pallet that is dropped off earlier in the chain and never picked up again.
        """
        dx, dy = self.side_of(pallet)
        cell = (self.pos[0] + dx, self.pos[1] + dy)
        if self.fleet.last_booking.get(cell, -1) > self.t:
            raise NoPlan("someone is booked through that slot later")
        self.undock(pallet)

    def side_of(self, pallet: int) -> Cell:
        return next(o for p, o in self.carry if p == pallet)

    def _distances(self, goals: Iterable[Cell]) -> dict[Cell, int]:
        """Moves needed from each cell to the nearest goal: a BFS field spreading out from the goals.

        It ignores bookings, so it guides the timed search in `walk` without replacing it,
        and it tells us at once when a goal can't be reached at all.

        Two ways to get one:
        - A robot dragging nothing, once the shelf is built (`Fleet.shelf` is set), reads a
          field computed once per goal and kept: the shelf's slots are the only walls. An
          empty slot is still treated as a wall, so robots never cut through the shelf.
        - Otherwise the field is built for this walk, around every pallet and robot parked for
          good, and only as far out as the robot plus a margin for detours.
        """
        f = self.fleet
        goals = frozenset(goals)
        fixed = f.shelf is not None and not (self.carry or self.lifted or self.set_down)
        if fixed:
            if goals in f.fields:
                return f.fields[goals]
            parked = f.shelf
        else:
            parked = {c for c, (r, _) in f.robot_rest.items() if r != self.robot}
            parked |= {c for c, _ in self.set_down.values()}
            for cell, rests in f.rests.items():
                if any(pr.end == INF and pr.start <= self.t and pr.pallet not in self.lifted for pr in rests):
                    parked.add(cell)
        offsets = [(0, 0), *(o for _, o in self.carry)]

        def fits(pos: Cell) -> bool:
            for dx, dy in offsets:
                x, y = pos[0] + dx, pos[1] + dy
                if not (0 <= x < WIDTH and 0 <= y < HEIGHT) or (x, y) in parked:
                    return False
            return True

        dist = {g: 0 for g in goals if fits(g)}
        queue = deque(dist)
        far_enough = INF
        while queue:
            pos = queue.popleft()
            d = dist[pos]
            if d >= far_enough:
                break
            if pos == self.pos and not fixed:
                far_enough = d + DETOUR
            for dx, dy in STEPS:
                nxt = (pos[0] + dx, pos[1] + dy)
                if nxt not in dist and fits(nxt):
                    dist[nxt] = d + 1
                    queue.append(nxt)
        if fixed:
            f.fields[goals] = dist
        return dist

    def walk(self, goals: Iterable[Cell], stay: int = 0, forever: bool = False, limit: int = 6000) -> None:
        """Move (waiting where needed) to a goal cell, arriving as early as possible.

        `stay`: the robot must be able to remain at the goal for that many more timesteps.
        `forever`: the goal must also be a safe place to end the chain.
        """
        self.fleet.searches += 1
        goals = frozenset(goals)
        dist = self._distances(goals)
        if self.pos not in dist:
            raise NoPlan("no route")
        horizon = self.t + dist[self.pos] + 150
        if forever:
            # A chain can't end on a cell someone has booked for later. Waiting nearby for the
            # booking to pass works for short waits; for long ones the search only burns time
            # before failing, so give up at once and let the robot try again later.
            f = self.fleet
            saved = self.pos
            soonest = INF
            for goal in goals:
                self.pos = goal
                soonest = min(soonest, max(f.last_booking.get(c, -1) for c in self._shape(goal)) + 1)
            self.pos = saved
            if soonest - (self.t + dist[self.pos]) > PATIENCE:
                raise NoPlan("the goal is booked for too long")
        if self._walk_straight(goals, dist, stay, forever):
            return
        start = (self.pos, self.t)
        came: dict[tuple[Cell, int], tuple[Cell, int]] = {}
        frontier = [(dist[self.pos], 0, self.pos, self.t)]
        seen = {start}
        tie = 0
        while frontier and len(seen) < limit:
            _, _, pos, t = heapq.heappop(frontier)
            if pos in goals:
                saved = (self.pos, self.t)
                self.pos, self.t = pos, t
                ok = self.can_stay(stay, forever) if (stay or forever) else True
                self.pos, self.t = saved
                if ok:
                    path = []
                    node = (pos, t)
                    while node != start:
                        path.append(node[0])
                        node = came[node]
                    for cell in reversed(path):
                        if cell != self.pos:
                            self.acts.append((self.t, "move", cell))
                        self._advance(cell)
                    return
            if t >= horizon:
                continue
            for dx, dy in (*STEPS, (0, 0)):
                nxt = (pos[0] + dx, pos[1] + dy)
                node = (nxt, t + 1)
                if node in seen or nxt not in dist or not self._can_be_at(nxt, t + 1, pos):
                    continue
                seen.add(node)
                came[node] = (pos, t)
                tie += 1
                heapq.heappush(frontier, (t + 1 + dist[nxt], tie, nxt, t + 1))
        raise NoPlan("no route in time")

    def _walk_straight(self, goals: frozenset[Cell], dist: dict[Cell, int], stay: int, forever: bool) -> bool:
        """The common case: follow the field downhill with no waiting. False if anything is in the way.

        Most walks are a picker moving a few cells along an empty lane. When a shortest route
        is free at every step, it is also the earliest arrival, so the timed search isn't needed.
        """
        pos, t = self.pos, self.t
        path = []
        while pos not in goals:
            here = dist[pos]
            for dx, dy in STEPS:
                nxt = (pos[0] + dx, pos[1] + dy)
                if dist.get(nxt, INF) < here and self._can_be_at(nxt, t + 1, pos):
                    break
            else:
                return False
            path.append(nxt)
            pos, t = nxt, t + 1
        saved = (self.pos, self.t)
        self.pos, self.t = pos, t
        ok = self.can_stay(stay, forever) if (stay or forever) else True
        self.pos, self.t = saved
        if not ok:
            return False
        for cell in path:
            self.acts.append((self.t, "move", cell))
            self._advance(cell)
        return True

    def walk_to(self, goal: Cell, stay: int = 0, forever: bool = False, limit: int = 6000) -> None:
        self.walk([goal], stay, forever, limit)

    # -- committing ----------------------------------------------------------

    def commit(self) -> None:
        """Book everything. The chain must end somewhere safe to rest (callers ask `walk` for that)."""
        f, r = self.fleet, self.robot
        if not self._safe_forever(self.pos, self.t):
            raise NoPlan("the chain ends where something else is booked later")
        old = f.robot_cell[r]
        del f.robot_rest[old]
        self._book(old, self.start)
        for _, (dx, dy) in f.carrying.get(r, ()):  # pallets that were resting, docked, beside the robot
            self._book((old[0] + dx, old[1] + dy), self.start, body=False)
        for state, pos, dragged in self.states:
            self._book(pos, state)
            for cell in dragged:
                self._book(cell, state, body=False)
        for cell, first, last in self.paused:
            for state in range(first, last + 1):
                self._book(cell, state, body=False)
        for pallet, docked_at in self.lifted.items():
            for pr in f.rests[f.pallet_cell[pallet]]:
                if pr.pallet == pallet and pr.end == INF:
                    pr.end = docked_at
        for pallet, (cell, since) in self.set_down.items():
            f.rests.setdefault(cell, []).append(PalletRest(pallet, since))
            f.pallet_cell[pallet] = cell
        for pallet, (dx, dy) in self.carry:  # ends still docked: these rest beside the robot
            cell = (self.pos[0] + dx, self.pos[1] + dy)
            f.rests.setdefault(cell, []).append(PalletRest(pallet, self.t))
            f.pallet_cell[pallet] = cell
        if self.carry:
            f.carrying[r] = list(self.carry)
        else:
            f.carrying.pop(r, None)
        f.robot_cell[r] = self.pos
        f.robot_rest[self.pos] = (r, self.t)
        f.free_at[r] = self.t
        f.actions.extend((t, r, kind, x, y) for t, kind, (x, y) in self.acts)
        for effect in self.on_commit:
            effect()

    def _book(self, cell: Cell, state: int, body: bool = True) -> None:
        """Record who is in `cell` in `state`: the robot's id for its body, ~id for a pallet it drags."""
        f = self.fleet
        f.bookings[(cell[0], cell[1], state)] = self.robot if body else ~self.robot
        if f.last_booking.get(cell, -1) < state:
            f.last_booking[cell] = state
