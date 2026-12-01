"""World: live state, copies for lookahead, and the `simulate` CLI."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from warehouse.__main__ import main
from warehouse.parser import load_worklist, parse_worklist
from warehouse.sim.actions import parse_solution
from warehouse.sim.systems import step
from warehouse.sim.world import World

REPO = Path(__file__).resolve().parents[1]
TOY = "1\n5 1\n1\n10\n1\n5 2 0\n1\n0\n"  # one robot above one pallet, one single-unit order
TOY_SOLUTION = "0 0 pick 5 2\n1 0 move 5 0\n2 0 fulfill 0 0\n"


def test_from_worklist_matches_the_initial_layout() -> None:
    wl = load_worklist(REPO / "worklists/BIG_ORDER.txt")
    world = World.from_worklist(wl)
    assert (world.robot_count, world.pallet_count, world.order_count) == (5, 240, 1000)
    assert (world.rx[0], world.ry[0]) == (wl.robots[0].position.x, wl.robots[0].position.y)
    assert world.count == world.max_count == [wl.sku_capacities[p.sku] for p in wl.pallets]
    assert world.robot_at(world.rx[3], world.ry[3]) == 3
    assert world.pallet_at(wl.pallets[7].position.x, wl.pallets[7].position.y) == 7
    assert world.robot_at(-1, 0) == world.pallet_at(60, 0) == -1  # off the grid is empty
    assert not world.completed


def test_copy_is_fully_independent() -> None:
    world = World.from_worklist(parse_worklist(TOY))
    lookahead = world.copy()
    actions = parse_solution(TOY_SOLUTION, 1)
    for t in range(3):
        assert step(lookahead, actions.actions_at(t)).violation is None
    assert lookahead.completed and lookahead.tick == 3
    # The world it was copied from saw none of it.
    assert (world.tick, world.ry[0], world.count[0], world.fulfilled_count) == (0, 1, 10, 0)
    assert world.storage[0] == Counter() and world.robot_at(5, 1) == 0 and world.robot_at(5, 0) == -1


def test_cli_accepts_a_robot_swap_only_when_asked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Two robots side by side trade cells. The run is incomplete either way; what matters is
    # whether the swap itself is reported as an error.
    (tmp_path / "wl.txt").write_text("2\n10 20\n11 20\n1\n9\n1\n30 30 0\n1\n0\n")
    (tmp_path / "s.txt").write_text("0 0 move 11 20\n0 1 move 10 20\n")
    args = ["simulate", str(tmp_path / "s.txt"), "--worklist", str(tmp_path / "wl.txt")]
    assert main(args) == 1
    assert "error[swap]" in capsys.readouterr().err
    assert main([*args, "--allow-swaps"]) == 1
    assert "incomplete" in capsys.readouterr().err


def test_cli_scores_a_complete_solution(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "wl.txt").write_text(TOY)
    (tmp_path / "s.txt").write_text(TOY_SOLUTION)
    assert main(["simulate", str(tmp_path / "s.txt"), "--worklist", str(tmp_path / "wl.txt")]) == 0
    assert "score: 3" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("solution", "message"),
    [
        ("0 0 pick 5 2\n", "incomplete"),
        ("0 0 move 9 9\n", "error[move-not-adjacent]"),
        ("0 0 jump 5 2\n", "error[unknown-action-kind]"),
    ],
)
def test_cli_reports_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], solution: str, message: str
) -> None:
    """Each bad solution makes the CLI exit 1 and print the matching message on stderr.

    **How the arguments get here.** Nothing in this file calls this function. pytest does, and
    it fills each parameter by *name*, from one of two places:

    - `solution` and `message` come from `@pytest.mark.parametrize` above. Its first argument
      names the parameters; each tuple in the list is one set of values. pytest calls this test
      once per tuple, so this is three tests, each named after its values, e.g.
      `test_cli_reports_failures[0 0 move 9 9\\n-error[move-not-adjacent]]`. Adding a case is
      one more line in the list, and each case passes or fails on its own.
    - `tmp_path` and `capsys` are *fixtures*, built into pytest. `tmp_path` is a fresh empty
      directory for each run, so cases can't trip over each other's files. `capsys` captures
      what the code under test prints; `capsys.readouterr()` returns it as `.out` and `.err`.

    Parametrizing keeps the shared setup in one place and puts the part that varies in a
    table you can read at a glance. The tests above it (for example
    `test_cli_scores_a_complete_solution`) use the same two fixtures without parametrize.
    """
    (tmp_path / "wl.txt").write_text(TOY)
    (tmp_path / "s.txt").write_text(solution)
    assert main(["simulate", str(tmp_path / "s.txt"), "--worklist", str(tmp_path / "wl.txt")]) == 1
    assert message in capsys.readouterr().err
