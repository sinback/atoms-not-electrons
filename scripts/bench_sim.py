"""Benchmark the simulator's step(): how many timesteps per second can a solver afford?

Plays BIG_ORDER.txt with every robot making a random legal move each timestep (moves are
the most expensive action to check), for a fixed number of timesteps. Not run in CI.

    PYTHONPATH=src python3 scripts/bench_sim.py [TIMESTEPS]
"""

from __future__ import annotations

import random
import sys
import time
from pathlib import Path

from warehouse.model import Position
from warehouse.parser import load_worklist
from warehouse.sim.actions import Action, ActionKind
from warehouse.sim.systems import step
from warehouse.sim.world import World

REPO = Path(__file__).resolve().parents[1]
NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def random_moves(world: World, rng: random.Random) -> list[Action]:
    taken: set[tuple[int, int]] = set()
    actions = []
    for r in range(world.robot_count):
        options = [
            (world.rx[r] + dx, world.ry[r] + dy)
            for dx, dy in NEIGHBORS
            if world.in_bounds(world.rx[r] + dx, world.ry[r] + dy)
            and world.pallet_at(world.rx[r] + dx, world.ry[r] + dy) < 0
            and world.robot_at(world.rx[r] + dx, world.ry[r] + dy) < 0
            and (world.rx[r] + dx, world.ry[r] + dy) not in taken
        ]
        if options:
            target = rng.choice(options)
            taken.add(target)
            actions.append(Action(r, ActionKind.MOVE, Position(*target)))
    return actions


def main() -> None:
    timesteps = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    world = World.from_worklist(load_worklist(REPO / "worklists/BIG_ORDER.txt"))
    rng = random.Random(0)
    plans = []
    probe = world.copy()
    for _ in range(timesteps):  # choose legal actions up front, so only step() is timed
        actions = random_moves(probe, rng)
        assert step(probe, actions).violation is None
        plans.append(actions)
    start = time.perf_counter()
    for actions in plans:
        step(world, actions)
    elapsed = time.perf_counter() - start
    print(f"{timesteps:,} timesteps x {world.robot_count} robots in {elapsed:.2f} s")
    print(f"{timesteps / elapsed:,.0f} timesteps/s, {elapsed / timesteps * 1e6:.1f} µs per timestep")


if __name__ == "__main__":
    main()
