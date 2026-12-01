"""Run a whole solution and score it the way the official testbench does.

"The testbench" here is always Tutor Intelligence's official one at
https://www.atomsnotelectrons.com/submit, which we vendor as vendor/ti-testbench/.

Score: the index of the timestep that fulfills the last order, plus 1 (timestep 0 is the
first). An incomplete or invalid solution scores -1. Also like the testbench:
- actions after the completing timestep are never checked or applied;
- a worklist with no orders scores 0 only for an empty solution (the testbench's own edge
  case: with no orders to fulfill, any action means the run never "completes").
"""

from __future__ import annotations

from dataclasses import dataclass

from warehouse.model import Grid, Worklist
from warehouse.sim.actions import Solution
from warehouse.sim.rules import Violation
from warehouse.sim.systems import step
from warehouse.sim.world import World


@dataclass(frozen=True, slots=True)
class SimResult:
    completed: bool
    score: int  # -1 unless completed
    violation: Violation | None
    world: World  # the final state (at the violation, if there is one)


def simulate(
    worklist: Worklist, solution: Solution, grid: Grid | None = None, allow_swaps: bool = False
) -> SimResult:
    world = World.from_worklist(worklist, grid)
    if world.completed and not solution.steps:
        return SimResult(True, 0, None, world)
    for t in range(solution.last_timestep + 1):
        result = step(world, solution.actions_at(t), allow_swaps)
        if result.violation:
            return SimResult(False, -1, result.violation, world)
        if result.fulfilled and world.completed:
            return SimResult(True, t + 1, None, world)
    return SimResult(False, -1, None, world)
