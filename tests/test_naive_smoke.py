"""Smoke tests for the naive solvers: on a tiny warehouse, the real referee accepts their output.

`naive/` sits outside the coverage and dead-code gates on purpose (see naive/README.md);
these tests are its safety net, and they tie the submitted solution file to the code that
produced it. The referee is the vendored testbench, run with Node; the submitted file is
also replayed through our own, stricter simulator.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from naive.__main__ import main
from warehouse import load_worklist
from warehouse.golden import MANIFEST_PATH, read_manifest
from warehouse.sim.actions import parse_solution
from warehouse.sim.simulate import simulate

REPO = Path(__file__).resolve().parent.parent
BIG_ORDER = REPO / "worklists/BIG_ORDER.txt"

# The file submitted to the leaderboard on 2026-12-01 (score 172,541), recorded in the golden manifest
# as the case `submission-1-supermarket` (`python3 -m warehouse.golden`).
SUBMITTED_SUPERMARKET_SHA256 = read_manifest(REPO / MANIFEST_PATH)["submission-1-supermarket"]["sha256"]

# 2 robots; 3 SKUs with capacity 3, so the orders below force several refills; 4 pallets in a
# double rack (so each is dockable from one side only, like the real warehouse); 4 distinct orders.
TINY = """\
2
5 20
12 10
3
3
3
3
4
10 10 0
11 10 1
10 11 2
11 11 0
4
0 0 1
1 1 2 2 0
2 2 2 1
0 0 0 2 1 1
"""


def score_with_referee(solution: Path, worklist: Path) -> dict:
    """The vendored referee's JSON report on `solution`. Fails with Node's stderr if it crashes."""
    referee = subprocess.run(
        ["node", str(REPO / "vendor/ti-testbench/cli.mjs"), str(solution), str(worklist)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert referee.stdout, f"the referee printed no report; stderr:\n{referee.stderr}"
    return json.loads(referee.stdout)


@pytest.mark.parametrize("style", ["milk_run", "supermarket"])
def test_the_referee_accepts_the_solution(style: str, tmp_path: Path) -> None:
    worklist = tmp_path / "tiny.txt"
    worklist.write_text(TINY)
    solution = tmp_path / "solution.txt"

    assert main([style, str(solution), "--worklist", str(worklist)]) == 0

    report = score_with_referee(solution, worklist)
    assert report["error"] is None
    assert report["completed"] is True
    assert report["fulfilledOrders"] == 4
    assert report["score"] == len(solution.read_text().splitlines())  # one robot acts per timestep


def test_the_supermarket_reproduces_the_submitted_file(tmp_path: Path) -> None:
    """Solution files aren't committed, so this ties the leaderboard entry to the code.

    Regenerating from BIG_ORDER.txt must give, byte for byte, the file that was submitted
    (identified by its SHA-256), and both the referee and our stricter simulator must score it
    the same. The milk run takes about a minute to generate, so only the tiny-warehouse test
    above covers it.
    """
    solution = tmp_path / "naive_supermarket.txt"
    assert main(["supermarket", str(solution), "--worklist", str(BIG_ORDER)]) == 0
    assert hashlib.sha256(solution.read_bytes()).hexdigest() == SUBMITTED_SUPERMARKET_SHA256

    report = score_with_referee(solution, BIG_ORDER)
    assert report["error"] is None
    assert (report["completed"], report["fulfilledOrders"], report["score"]) == (True, 1000, 172541)

    worklist = load_worklist(BIG_ORDER)
    ours = simulate(worklist, parse_solution(solution.read_text(), len(worklist.robots)))
    assert ours.violation is None
    assert (ours.completed, ours.world.fulfilled_count, ours.score) == (True, 1000, 172541)
