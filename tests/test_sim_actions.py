"""Solution files: parsing (strict, but accepting everything the referee accepts) and writing."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from warehouse import errors
from warehouse.model import Position
from warehouse.sim.actions import (
    Action,
    ActionKind,
    InvalidSolution,
    Solution,
    format_solution,
    parse_solution,
)

ROBOTS = 3


def parse(text: str) -> Solution:
    return parse_solution(text, ROBOTS, source="solution.txt")


def test_parses_actions_grouped_by_timestep() -> None:
    solution = parse("0 0 move 1 0\n0 1 pick 10 5\n1 0 move 2 0\n3 0 fulfill 0 0\n")
    assert solution.actions_at(0) == (
        Action(0, ActionKind.MOVE, Position(1, 0)),
        Action(1, ActionKind.PICK, Position(10, 5)),
    )
    assert solution.actions_at(2) == ()  # nobody acts: the timestep is simply absent
    assert solution.last_timestep == 3


def test_comments_blank_lines_and_case_are_accepted_like_the_referee() -> None:
    text = "# header\n\n0 0 MOVE 1 0\n   \n# done\n1 0 Pick 2 0\n"
    solution = parse(text)
    assert [a.kind for t in sorted(solution.steps) for a in solution.steps[t]] == [
        ActionKind.MOVE,
        ActionKind.PICK,
    ]


def test_negative_coordinates_parse_and_are_left_to_the_rules() -> None:
    assert parse("0 0 move -1 0\n").actions_at(0)[0].target == Position(-1, 0)


def test_empty_solution() -> None:
    solution = parse("")
    assert (solution.last_timestep, dict(solution.steps)) == (-1, {})


@pytest.mark.parametrize(
    ("text", "error", "line", "col"),
    [
        ("0 0 move 1\n", errors.ActionFormat, 1, 1),  # SB1: too few fields
        ("0 0 move 1 0 extra\n", errors.ActionFormat, 1, 14),  # points at the extra field
        ("x 0 move 1 0\n", errors.ActionNotInteger, 1, 1),  # SB2
        ("-1 0 move 1 0\n", errors.ActionNotInteger, 1, 1),  # timesteps are non-negative
        ("12abc 0 move 1 0\n", errors.ActionNotInteger, 1, 1),  # the referee would read 12
        ("0 0 move 1 0\n1 0 move 2 0\n0 1 move 3 0\n", errors.TimestepsOutOfOrder, 3, 1),  # SB3
        ("0 3 move 1 0\n", errors.UnknownRobot, 1, 3),  # SB4: robots are 0..2
        ("0 0 move 1 0\n0 0 pick 2 0\n", errors.DuplicateRobotAction, 2, 3),  # SB5
        ("0 0 jump 1 0\n", errors.UnknownActionKind, 1, 5),  # SB6
        ("0 0 move one 0\n", errors.ActionNotInteger, 1, 10),  # SB7
        ("0 0 move 1 0.5\n", errors.ActionNotInteger, 1, 12),
    ],
)
def test_errors_point_at_the_offending_token(text: str, error: type, line: int, col: int) -> None:
    with pytest.raises(error) as info:
        parse(text)
    assert (info.value.line, info.value.col) == (line, col), info.value.render()


def test_error_line_numbers_count_comments_and_blank_lines() -> None:
    with pytest.raises(errors.UnknownActionKind) as info:
        parse("# comment\n\n0 0 jump 1 0\n")
    assert info.value.line == 3


def test_solution_errors_render_like_worklist_errors() -> None:
    with pytest.raises(errors.SolutionError) as info:
        parse("0 0 jump 1 0\n")
    assert info.value.render().startswith(
        "solution.txt:1:5: error[unknown-action-kind]: unknown action 'jump'"
    )
    assert isinstance(info.value, errors.LocatedError)


def test_format_writes_timestep_order() -> None:
    solution = Solution.from_steps(
        {
            2: [Action(0, ActionKind.FULFILL, Position(0, 0))],
            0: [Action(1, ActionKind.MOVE, Position(5, 5)), Action(0, ActionKind.PICK, Position(3, 4))],
        }
    )
    assert format_solution(solution) == "0 1 move 5 5\n0 0 pick 3 4\n2 0 fulfill 0 0\n"


def test_from_steps_rejects_solver_bugs() -> None:
    with pytest.raises(InvalidSolution, match="negative timestep"):
        Solution.from_steps({-1: [Action(0, ActionKind.MOVE, Position(0, 0))]})
    with pytest.raises(InvalidSolution, match="more than one action"):
        Solution.from_steps({0: [Action(0, ActionKind.MOVE, Position(0, 0))] * 2})


def test_from_steps_drops_empty_timesteps() -> None:
    assert dict(
        Solution.from_steps({0: [], 1: [Action(0, ActionKind.MOVE, Position(0, 0))]}).steps
    ).keys() == {1}


def test_solution_is_immutable() -> None:
    solution = parse("0 0 move 1 0\n")
    with pytest.raises(TypeError):
        solution.steps[1] = ()  # type: ignore[index]
    assert isinstance(solution.actions_at(0), tuple)


actions = st.builds(
    Action,
    robot=st.integers(0, ROBOTS - 1),
    kind=st.sampled_from(ActionKind),
    target=st.builds(Position, st.integers(-2, 61), st.integers(-2, 41)),
)


@st.composite
def solutions(draw: st.DrawFn) -> Solution:
    steps = {}
    for t in draw(st.lists(st.integers(0, 50), unique=True, max_size=8)):
        chosen = draw(st.lists(actions, max_size=ROBOTS, unique_by=lambda a: a.robot))
        steps[t] = chosen
    return Solution.from_steps(steps)


@given(solutions())
def test_round_trip(solution: Solution) -> None:
    assert parse(format_solution(solution)) == solution
