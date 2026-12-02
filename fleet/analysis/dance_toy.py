"""A frictionless toy for the "fleet dance" setup idea.

    PYTHONPATH=src python3 -m fleet.analysis.dance_toy

The question: if pallets ride whichever robot is heading their way, and get off when it stops
heading their way, how much faster is setup than with trips (gather a few pallets, deliver
them all yourself)? Before building that in the real planner, this toy asks whether the
decision rule is any good at all.

Frictionless means: the real map, pallets, slots and robot starts, but nothing blocks
anything. A robot holds up to `seats` pallets with no sides; picking one up or putting one
down takes one timestep, standing on its cell. So the times are far better than a real plan
could reach. What matters is the comparison between the two styles in the same toy world,
and the rate: cells of pallet progress per robot-timestep (3.0 would be every robot always
carrying three pallets straight towards their slots).

The dance rule, each timestep, for each robot:
- standing on the slot of a pallet it holds: deliver it;
- a seat is free: take the loose pallet p with the best  gain - price * (detour + 2),  if
  positive, where gain is how much nearer p's slot the robot's next stop is than p is now;
- a held pallet q would be carried `backwards` or more cells away from its slot by going on
  to the next stop, and is nearer its slot than where it was picked up: put it down here;
- otherwise step towards the nearest slot among the held pallets, choosing among the
  shortest ways the step that helps the other held pallets most.
An empty robot fetches the nearest loose pallet.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field

from fleet.lanes import Solver, Tuning
from warehouse import load_worklist

Cell = tuple[int, int]


def d(a: Cell, b: Cell) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


@dataclass
class Robot:
    at: Cell
    load: list[int] = field(default_factory=list)
    fetching: int | None = None
    gathering: bool = True  # trips only: still collecting for this trip
    first: int | None = None  # trips only: the pallet this trip was started for


@dataclass
class Result:
    timesteps: int
    progress: int
    pickups: int
    putdowns: int  # not counting deliveries
    by_load: list[int]  # robot-timesteps spent moving with 0, 1, 2, ... pallets
    handling: int  # robot-timesteps spent picking up, putting down or delivering
    idle: int

    @property
    def rate(self) -> float:
        return self.progress / (self.robots * self.timesteps)

    robots: int = 5


def simulate(  # one loop is easier to follow than six small functions here
    dance: bool, seats: int = 3, price: float = 1.0, backwards: int = 4, match: float = 1.0
) -> Result:
    wl = load_worklist("worklists/BIG_ORDER.txt")
    slot: dict[int, Cell] = dict(Solver(wl, Tuning()).slot)
    at: dict[int, Cell] = {p.id: tuple(p.position) for p in wl.pallets}
    origin = dict(at)  # where each pallet was last picked up
    loose = set(at)  # not delivered, not held, not being fetched
    left = len(at)
    robots = [Robot(tuple(r.position)) for r in wl.robots]
    progress = sum(d(at[p], slot[p]) for p in at)
    by_load = [0] * (seats + 1)
    pickups = putdowns = handling = idle = 0
    t = 0

    def step(robot: Robot, goal: Cell) -> None:
        x, y = robot.at
        ways = []
        if goal[0] != x:
            ways.append((x + (1 if goal[0] > x else -1), y))
        if goal[1] != y:
            ways.append((x, y + (1 if goal[1] > y else -1)))
        robot.at = max(ways, key=lambda c: sum(d(robot.at, slot[q]) - d(c, slot[q]) for q in robot.load))
        by_load[len(robot.load)] += 1

    while left and t < 20000:
        for robot in robots:
            here, load = robot.at, robot.load
            if robot.fetching is not None:
                p = robot.fetching
                if here == at[p]:
                    load.append(p)
                    origin[p] = here
                    robot.fetching = None
                    robot.first = p if robot.first is None else robot.first
                    pickups += 1
                    handling += 1
                else:
                    step(robot, at[p])
                continue
            arrived = next((q for q in load if slot[q] == here), None)
            if arrived is not None:
                load.remove(arrived)
                left -= 1
                handling += 1
                if not load:
                    robot.gathering, robot.first = True, None
                continue
            stop = slot[min(load, key=lambda q: d(here, slot[q]))] if load else None
            choice = None
            if loose and not load:
                choice = min(loose, key=lambda p: (d(here, at[p]), p))
            elif loose and len(load) < seats and dance:
                best = 0.0
                for p in loose:
                    detour = d(here, at[p]) + d(at[p], stop) - d(here, stop)
                    worth = d(at[p], slot[p]) - d(stop, slot[p]) - price * (detour + 2)
                    if worth > best:
                        best, choice = worth, p
            elif loose and len(load) < seats and robot.gathering:
                home = slot[robot.first]
                choice = min(loose, key=lambda p: (d(here, at[p]) + match * d(slot[p], home), p))
            if choice is not None:
                loose.discard(choice)
                robot.fetching = choice
                if here == at[choice]:
                    load.append(choice)
                    origin[choice] = here
                    robot.fetching = None
                    robot.first = choice if robot.first is None else robot.first
                    pickups += 1
                    handling += 1
                else:
                    step(robot, at[choice])
                continue
            robot.gathering = False
            if not load:
                idle += 1
                continue
            if dance:
                off = next(
                    (
                        q
                        for q in load
                        if d(stop, slot[q]) - d(here, slot[q]) >= backwards
                        and d(here, slot[q]) < d(origin[q], slot[q])
                    ),
                    None,
                )
                if off is not None:
                    load.remove(off)
                    at[off] = here
                    loose.add(off)
                    putdowns += 1
                    handling += 1
                    continue
            step(robot, stop)
            for q in load:
                at[q] = robot.at
        t += 1
    return Result(t, progress, pickups, putdowns, by_load, handling, idle, len(robots))


def simulate_sweep(  # one loop again: the three jobs share all their state
    seats: int = 3, trunk: int = 15, reach: int = 8, direct: int = 0
) -> Result:
    """The sweep dance: split every pallet's journey into north-south and east-west.

    One row of the floor, y = `trunk`, is the bus line. Three jobs, and an empty robot takes
    whichever has the most waiting per robot already doing it:
    - feeder: gather pallets that stand close together in the racks (within `reach` of each
      other), carry them straight to the trunk, and set them down there;
    - bus: sweep along the trunk like a lift. Going east it carries only eastbound pallets,
      sets each down at its slot's column and takes on others as seats free up; then west;
    - lifter: gather pallets waiting on the trunk at their own columns and put each in its slot.
    A pallet whose slot column is within `direct` columns of where its feeder reaches the
    trunk skips the bus: the feeder walks it to its column.
    """
    wl = load_worklist("worklists/BIG_ORDER.txt")
    slot: dict[int, Cell] = dict(Solver(wl, Tuning()).slot)
    at: dict[int, Cell] = {p.id: tuple(p.position) for p in wl.pallets}
    waiting: dict[str, set[int]] = {"feeder": set(at), "bus": set(), "lifter": set()}
    left = len(at)
    robots = [Robot(tuple(r.position)) for r in wl.robots]
    job = ["feeder"] * len(robots)
    heading = [1 if i % 2 else -1 for i in range(len(robots))]
    unloading = [False] * len(robots)
    progress = sum(d(at[p], slot[p]) for p in at)
    by_load = [0] * (seats + 1)
    pickups = putdowns = handling = idle = 0
    t = 0

    def step(robot: Robot, goal: Cell, vertical_first: bool = False) -> None:
        x, y = robot.at
        if goal[1] != y and (vertical_first or goal[0] == x):
            robot.at = (x, y + (1 if goal[1] > y else -1))
        else:
            robot.at = (x + (1 if goal[0] > x else -1), y)
        by_load[len(robot.load)] += 1
        for q in robot.load:
            at[q] = robot.at

    def on_trunk(p: int) -> None:
        """Pallet p has just been set down on the trunk: does it need the bus, or only a lift?"""
        waiting["lifter" if at[p][0] == slot[p][0] else "bus"].add(p)

    while left and t < 20000:
        for i, robot in enumerate(robots):
            here, load = robot.at, robot.load
            if not load and robot.fetching is None and not unloading[i]:
                doing = {
                    name: sum(1 for j, other in enumerate(job) if other == name and j != i)
                    for name in waiting
                }
                job[i] = max(
                    waiting, key=lambda name: (len(waiting[name]) / (doing[name] + 1), name == job[i])
                )
                if not waiting[job[i]]:
                    idle += 1
                    continue
            if robot.fetching is not None:
                p = robot.fetching
                if here == at[p]:
                    load.append(p)
                    robot.fetching = None
                    pickups += 1
                    handling += 1
                else:
                    step(robot, at[p])
                continue
            if job[i] == "feeder":
                near = [p for p in waiting["feeder"] if not load or d(here, at[p]) <= reach]
                if near and len(load) < seats and not unloading[i]:
                    robot.fetching = min(near, key=lambda p: (d(here, at[p]), p))
                    waiting["feeder"].discard(robot.fetching)
                    continue
                unloading[i] = bool(load)
                if not load:
                    continue
                if here[1] != trunk:
                    step(robot, (here[0], trunk))
                    continue
                home = next((q for q in load if slot[q][0] == here[0]), None)
                close = [q for q in load if abs(slot[q][0] - here[0]) <= direct]
                if home is None and close:
                    step(robot, (slot[min(close, key=lambda q: abs(slot[q][0] - here[0]))][0], trunk))
                    continue
                off = home if home is not None else load[0]
                load.remove(off)
                on_trunk(off)
                putdowns += 1
                handling += 1
                unloading[i] = bool(load)
            elif job[i] == "bus":
                if here[1] != trunk:
                    target = min(waiting["bus"], key=lambda p: d(here, at[p]))
                    step(robot, at[target], vertical_first=True)
                    continue
                home = next((q for q in load if slot[q][0] == here[0]), None)
                if home is not None:
                    load.remove(home)
                    waiting["lifter"].add(home)
                    putdowns += 1
                    handling += 1
                    continue
                going = heading[i]
                on = next(
                    (p for p in waiting["bus"] if at[p] == here and (slot[p][0] - here[0]) * going > 0), None
                )
                if on is not None and len(load) < seats:
                    waiting["bus"].discard(on)
                    load.append(on)
                    pickups += 1
                    handling += 1
                    continue
                ahead = any((at[p][0] - here[0]) * going > 0 for p in waiting["bus"])
                if load or ahead:
                    step(robot, (here[0] + going, trunk))
                else:
                    heading[i] = -going
                    idle += 1
            else:  # lifter
                arrived = next((q for q in load if slot[q] == here), None)
                if arrived is not None:
                    load.remove(arrived)
                    left -= 1
                    handling += 1
                    unloading[i] = bool(load)
                    continue
                near = [p for p in waiting["lifter"] if not load or d(here, at[p]) <= reach]
                if near and len(load) < seats and not unloading[i]:
                    robot.fetching = min(near, key=lambda p: (d(here, at[p]), p))
                    waiting["lifter"].discard(robot.fetching)
                    continue
                unloading[i] = bool(load)
                if load:
                    step(robot, slot[min(load, key=lambda q: d(here, slot[q]))])
        t += 1
    return Result(t, progress, pickups, putdowns, by_load, handling, idle, len(robots))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.dance_toy", description=__doc__.splitlines()[0])
    parser.parse_args(argv)

    def show(name: str, r: Result) -> None:
        moving = sum(r.by_load) or 1
        shares = " ".join(f"{n}:{100 * v / moving:.0f}%" for n, v in enumerate(r.by_load))
        print(
            f"{name:42s} ends {r.timesteps:5d}  rate {r.rate:.2f}  pickups {r.pickups:4d}  "
            f"put-downs {r.putdowns:4d}  handling {100 * r.handling / (r.robots * r.timesteps):4.1f}%  "
            f"moving with n pallets {shares}"
        )

    for seats in (3, 4):
        print(f"\n{seats} seats")
        if seats == 3:
            show("trips, one pallet each", simulate(False, 1))
        for match in (0.0, 1.0, 2.0):
            show(f"trips, riders by slot weight {match}", simulate(False, seats, match=match))
        for price in (0.5, 1.0, 1.5, 2.0):
            for backwards in (1, 4, 8, 99):
                show(
                    f"dance, price {price}, put down at {backwards}", simulate(True, seats, price, backwards)
                )
    for seats in (3, 4):
        print(f"\n{seats} seats, the sweep")
        runs = [
            (simulate_sweep(seats, trunk, reach, direct), trunk, reach, direct)
            for trunk in (2, 5, 8, 11, 14, 16, 18)
            for reach in (4, 8, 16)
            for direct in (0, 3, 8)
        ]
        for r, trunk, reach, direct in sorted(runs, key=lambda run: run[0].timesteps)[:6]:
            show(f"sweep, trunk y={trunk}, reach {reach}, direct {direct}", r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
