"""The multi-robot solver, judged by the real referee (the vendored testbench, run with Node).

`fleet/` sits outside the coverage and dead-code gates, like `naive/`. The full run takes
about twenty seconds, so the default suite checks only the setup phase, where all five robots
move at once and every pallet is dragged and re-gripped: the part most likely to collide.
Set FLEET_FULL=1 to run the whole thing and check the score we claim.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from fleet.lanes import ROW_Y, SHELF_X, Solver
from warehouse import load_worklist

REPO = Path(__file__).resolve().parent.parent
SCORE = 42001


def referee(solution: Path) -> dict:
    result = subprocess.run(
        ["node", str(REPO / "vendor/ti-testbench/cli.mjs"), str(solution)],
        capture_output=True,
        text=True,
        check=False,
    )
    return json.loads(result.stdout)


def test_setup_moves_every_pallet_to_its_slot_without_breaking_a_rule(tmp_path: Path) -> None:
    solver = Solver(load_worklist(REPO / "worklists/BIG_ORDER.txt"))
    fleet = solver.solve(setup_only=True)

    assert not solver.jobs
    assert sorted(fleet.pallet_cell) == sorted(solver.slot.values())
    in_rows = [c for c in fleet.pallet_cell if c[0] in SHELF_X]
    assert len(in_rows) == 235 and {y for _, y in in_rows} == set(ROW_Y)

    solution = tmp_path / "setup.txt"
    solution.write_text(fleet.solution_text())
    report = referee(solution)
    assert report["error"] is None  # legal so far; no orders are fulfilled yet
    assert report["fulfilledOrders"] == 0


@pytest.mark.skipif(not os.environ.get("FLEET_FULL"), reason="takes about two minutes; set FLEET_FULL=1")
def test_the_full_run_scores_what_we_claim(tmp_path: Path) -> None:
    solver = Solver(load_worklist(REPO / "worklists/BIG_ORDER.txt"))
    solution = tmp_path / "fleet_lanes.txt"
    solution.write_text(solver.solve().solution_text())
    report = referee(solution)
    assert report["error"] is None
    assert (report["completed"], report["fulfilledOrders"], report["score"]) == (True, 1000, SCORE)
