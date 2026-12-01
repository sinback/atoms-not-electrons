"""Our simulator's rules: one minimal scenario per Rule, plus the phase-order semantics.

Each scenario is a tiny worklist (mostly on row 20, or near the zone rows) and a few
timesteps of actions. test_sim_differential.py checks the same rules against the referee.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import pytest

from warehouse.model import Position
from warehouse.parser import parse_worklist
from warehouse.sim.actions import Action, ActionKind, Solution, parse_solution
from warehouse.sim.rules import Rule, check_timestep
from warehouse.sim.simulate import SimResult, simulate
from warehouse.sim.world import World

Cell = tuple[int, int]


def worklist_text(
    robots: Sequence[Cell],
    pallets: Sequence[tuple[int, int, int]],
    orders: Sequence[str] = ("0",),
    capacity: int = 100,
) -> str:
    lines = [str(len(robots)), *(f"{x} {y}" for x, y in robots), "1", str(capacity)]
    lines += [str(len(pallets)), *(f"{x} {y} {s}" for x, y, s in pallets), str(len(orders)), *orders]
    return "\n".join(lines) + "\n"


def run(
    robots: Sequence[Cell],
    pallets: Sequence[tuple[int, int, int]],
    solution: str,
    orders: Sequence[str] = ("0",),
    capacity: int = 100,
) -> SimResult:
    wl = parse_worklist(worklist_text(robots, pallets, orders, capacity))
    return simulate(wl, parse_solution(solution, len(wl.robots)))


def rule_of(result: SimResult) -> Rule | None:
    return result.violation.rule if result.violation else None


STOCK = [(30, 30, 0)]  # a pallet out of the way, so every scenario has something to order

# (rule, robots, pallets, solution, orders)
CASES = [
    # per action, against the start-of-timestep state
    (Rule.MOVE_NOT_ADJACENT, [(10, 20)], STOCK, "0 0 move 12 20", ("0",)),
    (Rule.MOVE_OUT_OF_BOUNDS, [(0, 20)], STOCK, "0 0 move -1 20", ("0",)),
    (Rule.MOVE_INTO_PALLET, [(10, 20)], [(11, 20, 0)], "0 0 move 11 20", ("0",)),
    (Rule.PICK_NOT_ADJACENT, [(10, 20)], [(12, 20, 0)], "0 0 pick 12 20", ("0",)),
    (Rule.PICK_NO_PALLET, [(10, 20)], STOCK, "0 0 pick 11 20", ("0",)),
    (Rule.FULFILL_OUTSIDE_ZONE, [(10, 20)], STOCK, "0 0 fulfill 0 0", ("0",)),
    (Rule.FULFILL_EMPTY_STORAGE, [(10, 0)], STOCK, "0 0 fulfill 0 0", ("0",)),
    # picks one unit, but the only order wants two
    (Rule.FULFILL_NO_MATCHING_ORDER, [(5, 0)], [(5, 1, 0)], "0 0 pick 5 1\n1 0 fulfill 0 0", ("0 0",)),
    (Rule.DOCK_NOT_ADJACENT, [(10, 20)], [(12, 20, 0)], "0 0 dock 12 20", ("0",)),
    (Rule.DOCK_NO_PALLET, [(10, 20)], STOCK, "0 0 dock 11 20", ("0",)),
    (Rule.DOCK_ALREADY_DOCKED, [(10, 20), (12, 20)], [(11, 20, 0)], "0 0 dock 11 20\n1 1 dock 11 20", ("0",)),
    (Rule.UNDOCK_NO_PALLET, [(10, 20)], STOCK, "0 0 undock 11 20", ("0",)),
    (Rule.UNDOCK_NOT_OWN_PALLET, [(10, 20)], [(11, 20, 0)], "0 0 undock 11 20", ("0",)),
    # conflicts between robots in one timestep
    (Rule.MOVE_SAME_TARGET, [(10, 20), (12, 20)], STOCK, "0 0 move 11 20\n0 1 move 11 20", ("0",)),
    (Rule.MOVE_INTO_STATIONARY_ROBOT, [(10, 20), (11, 20)], STOCK, "0 0 move 11 20", ("0",)),
    (Rule.DOCK_SAME_PALLET, [(10, 20), (12, 20)], [(11, 20, 0)], "0 0 dock 11 20\n0 1 dock 11 20", ("0",)),
    # robot 0 pushes its east pallet onto the stationary robot 1
    (
        Rule.DRAGGED_PALLET_HITS_ROBOT,
        [(10, 20), (12, 20)],
        [(11, 20, 0)],
        "0 0 dock 11 20\n1 0 move 11 20",
        ("0",),
    ),
    # robot 0 pushes its east pallet onto an undocked pallet
    (
        Rule.DRAGGED_PALLET_HITS_PALLET,
        [(10, 20)],
        [(11, 20, 0), (12, 20, 0)],
        "0 0 dock 11 20\n1 0 move 11 20",
        ("0",),
    ),
    # robot at x=1 drags its west pallet off the grid
    (Rule.DRAGGED_PALLET_OUT_OF_BOUNDS, [(1, 20)], [(0, 20, 0)], "0 0 dock 0 20\n1 0 move 0 20", ("0",)),
    # strict: head-on swap of two robots
    (Rule.SWAP, [(10, 20), (11, 20)], STOCK, "0 0 move 11 20\n0 1 move 10 20", ("0",)),
    # strict: two dragged pallets land on (12, 10)
    (
        Rule.SHARED_LANDING,
        [(10, 10), (13, 11)],
        [(11, 10, 0), (13, 10, 0)],
        "0 0 dock 11 10\n0 1 dock 13 10\n1 0 move 11 10\n1 1 move 12 11",
        ("0",),
    ),
    # strict: two robots hold one unit each, but only one single-unit order exists
    (
        Rule.FULFILL_ORDER_TAKEN,
        [(5, 0), (7, 0)],
        [(5, 1, 0), (7, 1, 0)],
        "0 0 pick 5 1\n0 1 pick 7 1\n1 0 fulfill 0 0\n1 1 fulfill 0 0",
        ("0", "0 0"),
    ),
    # strict: the referee reads the off-grid target (111, 19) as cell (11, 20), robot 0's own pallet
    (Rule.UNDOCK_OFF_GRID, [(10, 20)], [(11, 20, 0)], "0 0 dock 11 20\n1 0 undock 111 19", ("0",)),
    # an off-grid undock that the referee rejects too: its lookup finds no pallet, or another robot's
    (Rule.UNDOCK_NO_PALLET, [(10, 20)], STOCK, "0 0 undock 111 19", ("0",)),
    (Rule.UNDOCK_NOT_OWN_PALLET, [(10, 20)], [(11, 20, 0)], "0 0 undock 111 19", ("0",)),
]


@pytest.mark.parametrize(
    ("rule", "robots", "pallets", "solution", "orders"), CASES, ids=[c[0].name for c in CASES]
)
def test_rule(
    rule: Rule,
    robots: list[Cell],
    pallets: list[tuple[int, int, int]],
    solution: str,
    orders: tuple[str, ...],
) -> None:
    result = run(robots, pallets, solution, orders)
    assert rule_of(result) is rule, result.violation and result.violation.render()
    assert result.score == -1 and not result.completed


def test_pick_from_an_empty_pallet() -> None:
    result = run([(10, 20)], [(11, 20, 0)], "0 0 pick 11 20\n1 0 pick 11 20", capacity=1)
    assert rule_of(result) is Rule.PICK_EMPTY_PALLET


def test_picks_together_exceeding_a_pallets_stock() -> None:
    result = run([(10, 20), (12, 20)], [(11, 20, 0)], "0 0 pick 11 20\n0 1 pick 11 20", capacity=1)
    assert rule_of(result) is Rule.PICKS_EXCEED_STOCK
    assert result.violation.robot == 1  # the pick after the stock runs out, in file order


def test_no_such_robot_is_caught_for_solutions_built_in_code() -> None:
    """Parsing rejects unknown robots earlier, but a solver can build any Solution."""
    wl = parse_worklist(worklist_text([(10, 20)], STOCK))
    solution = Solution.from_steps({0: [Action(5, ActionKind.MOVE, Position(10, 21))]})
    assert rule_of(simulate(wl, solution)) is Rule.NO_SUCH_ROBOT


def test_swap_between_a_robot_and_a_dragged_pallet() -> None:
    """Robot 0 steps into a pallet's cell while robot 1 drags that pallet into robot 0's cell."""
    result = run([(10, 20), (11, 21)], [(11, 20, 0)], "0 1 dock 11 20\n1 0 move 11 20\n1 1 move 10 21")
    assert rule_of(result) is Rule.SWAP


def test_robot_landing_where_a_dragged_pallet_lands() -> None:
    result = run([(10, 10), (12, 11)], [(11, 10, 0)], "0 0 dock 11 10\n1 0 move 11 10\n1 1 move 12 10")
    assert rule_of(result) is Rule.SHARED_LANDING


# --- what's allowed ----------------------------------------------------------------------------


def test_trains_are_allowed() -> None:
    result = run([(10, 20), (11, 20), (12, 20)], STOCK, "0 2 move 13 20\n0 1 move 12 20\n0 0 move 11 20")
    assert result.violation is None
    assert list(zip(result.world.rx, result.world.ry, strict=True)) == [(11, 20), (12, 20), (13, 20)]


def test_a_loop_of_four_robots_rotating_is_a_train_too() -> None:
    robots = [(10, 20), (11, 20), (11, 21), (10, 21)]
    solution = "0 0 move 11 20\n0 1 move 11 21\n0 2 move 10 21\n0 3 move 10 20"
    assert run(robots, STOCK, solution).violation is None


def test_a_robot_may_push_its_own_pallet() -> None:
    result = run([(10, 20)], [(11, 20, 0)], "0 0 dock 11 20\n1 0 move 11 20")
    assert result.violation is None
    assert (result.world.px[0], result.world.py[0]) == (12, 20)


# --- phase-order semantics -----------------------------------------------------------------------


def test_complete_run_scores_last_fulfilling_timestep_plus_one() -> None:
    result = run([(5, 1)], [(5, 2, 0)], "0 0 pick 5 2\n1 0 move 5 0\n2 0 fulfill 0 0")
    assert (result.completed, result.score, result.violation) == (True, 3, None)


def test_a_pick_from_a_pallet_being_dragged_away_uses_its_start_of_timestep_cell() -> None:
    result = run([(10, 10), (11, 11)], [(11, 10, 0)], "0 0 dock 11 10\n1 0 move 11 10\n1 1 pick 11 10")
    world = result.world
    assert result.violation is None
    assert world.storage[1] == Counter({0: 1})
    assert (world.px[0], world.py[0], world.count[0]) == (12, 10, 99)


def test_a_pallet_docked_and_parked_on_the_replenishment_row_refills_that_timestep() -> None:
    result = run(
        [(5, 38)], [(6, 38, 0)], "0 0 pick 6 38\n1 0 dock 6 38\n2 0 move 5 39\n3 0 pick 6 39", capacity=1
    )
    assert result.violation is None
    assert result.world.storage[0] == Counter({0: 2})


def test_fulfill_completes_the_first_matching_order_in_file_order() -> None:
    result = run(
        [(5, 1)], [(5, 2, 0)], "0 0 pick 5 2\n1 0 move 5 0\n2 0 fulfill 0 0", orders=("0 0", "0", "0")
    )
    assert result.world.fulfilled == [False, True, False]
    assert result.world.storage[0] == Counter()


def test_actions_after_completion_are_never_checked() -> None:
    result = run([(5, 1)], [(5, 2, 0)], "0 0 pick 5 2\n1 0 move 5 0\n2 0 fulfill 0 0\n9 0 move 50 50")
    assert (result.completed, result.score) == (True, 3)


def test_zero_orders_scores_zero_only_for_an_empty_solution() -> None:
    assert run([(5, 1)], STOCK, "", orders=()).score == 0
    assert run([(5, 1)], STOCK, "0 0 move 5 2", orders=()).score == -1


def test_a_violation_leaves_the_world_as_it_was_before_that_timestep() -> None:
    result = run([(10, 20)], STOCK, "0 0 move 11 20\n1 0 move 13 20")
    assert result.violation.timestep == 1
    assert (result.world.rx[0], result.world.ry[0], result.world.tick) == (11, 20, 1)


def test_violations_render_with_the_testbench_code_or_as_strict() -> None:
    referee = run([(10, 20)], STOCK, "0 0 move 12 20").violation.render()
    strict = run([(10, 20), (11, 20)], STOCK, "0 0 move 11 20\n0 1 move 10 20").violation.render()
    assert (
        referee.startswith("timestep 0: robot 0: error[move-not-adjacent]")
        and "(testbench: error B)" in referee
    )
    assert "error[swap]" in strict and strict.endswith("(strict rule)")


def test_undock_leaves_the_pallet_behind() -> None:
    result = run([(10, 20)], [(11, 20, 0)], "0 0 dock 11 20\n1 0 undock 11 20\n2 0 move 9 20")
    world = result.world
    assert result.violation is None
    assert (world.rx[0], world.px[0], world.docked[0], world.docked_to[0]) == (9, 11, [], None)


def test_timesteps_without_actions_just_pass() -> None:
    result = run([(5, 1)], [(5, 2, 0)], "0 0 pick 5 2\n5 0 move 5 0\n9 0 fulfill 0 0")
    assert (result.completed, result.score) == (True, 10)


def test_checking_no_actions_finds_nothing() -> None:
    world = World.from_worklist(parse_worklist(worklist_text([(10, 20)], STOCK)))
    assert check_timestep(world, []) is None
