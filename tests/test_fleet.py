"""The multi-robot solver, judged by the real referee (the vendored testbench, run with Node).

`fleet/` sits outside the coverage and dead-code gates, like `naive/`. One test checks the
setup phase alone, where all five robots move at once and every pallet is dragged and
re-gripped. The other runs the whole solver (about twenty seconds) and checks the score we claim.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fleet.lanes import ROW_Y, SETUP_PLAN, SHELF_X, Solver
from warehouse import load_worklist

REPO = Path(__file__).resolve().parent.parent
SCORE = 35985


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

    assert not solver.setup.jobs
    assert sorted(fleet.pallet_cell) == sorted(solver.layout.slot.values())
    # The default settings must be the searched setup plan, with every switch on.
    tuning = solver.tuning
    assert tuning.step_in and tuning.haul_match > 0 and tuning.top_first > 0
    assert len(tuning.haul_keys) == len(solver.wl.pallets)
    assert max(fleet.free_at) == SETUP_PLAN["setup"][0] < 1900
    in_rows = [c for c in fleet.pallet_cell if c[0] in SHELF_X]
    assert len(in_rows) == 235 and {y for _, y in in_rows} == set(ROW_Y)

    solution = tmp_path / "setup.txt"
    solution.write_text(fleet.solution_text())
    report = referee(solution)
    assert report["error"] is None  # legal so far; no orders are fulfilled yet
    assert report["fulfilledOrders"] == 0


def test_the_full_run_scores_what_we_claim(tmp_path: Path) -> None:
    solver = Solver(load_worklist(REPO / "worklists/BIG_ORDER.txt"))
    solver.logs.skips = []  # the analysis log (fleet/analysis/) must not change the run
    solution = tmp_path / "fleet_lanes.txt"
    # Stopping and resuming, and going back to a snapshot, must not change the run at all
    # (fleet/checkpoint.py depends on it). So the claimed score is reached the hard way:
    # stop, save, run on, abandon that and go back, then finish.
    solver.solve(until=30000)
    snapshot = solver.snapshot()
    solver.solve(until=31000)
    solver.restore(snapshot)
    solution.write_text(solver.solve().solution_text())
    report = referee(solution)
    assert report["error"] is None
    assert (report["completed"], report["fulfilledOrders"], report["score"]) == (True, 1000, SCORE)
    # Which kinds of skip a run has depends on the run; only these three exist.
    reasons = {reason for *_, reason in solver.logs.skips}
    assert reasons and reasons <= {"empty", "away", "booked"}
    # The refill log (for fleet.analysis) records every refill and every completed trip.
    assert len(solver.logs.refills) == solver.stats.refills
    assert len({r.trip for r in solver.logs.refills}) == solver.stats.trip_count
