"""Golden cases for the naive solvers (see `src/warehouse/golden.py`).

Outside the coverage and dead-code gates, like the solvers themselves.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from naive import milk_run, supermarket
from warehouse import load_worklist
from warehouse.golden import DEFAULT_WORKLIST, Case

TINY = Path("golden/tiny_worklist.txt")  # the two-robot warehouse from tests/test_naive_smoke.py


def _solve(style: str, worklist: Path) -> tuple[str, int]:
    solve = {"milk_run": milk_run.solve, "supermarket": supermarket.solve}[style]
    driver = solve(load_worklist(worklist))
    return driver.solution_text(), driver.t  # one robot acts per timestep, so the score is the step count


def cases() -> list[Case]:
    return [
        # Refactor guard: both styles on a small worklist.
        Case("naive-milk-run-tiny", partial(_solve, "milk_run", TINY), "fast", TINY),
        Case("naive-supermarket-tiny", partial(_solve, "supermarket", TINY), "fast", TINY),
        # The uploaded file; its hash used to be a constant in tests/test_naive_smoke.py.
        Case("submission-1-supermarket", partial(_solve, "supermarket", DEFAULT_WORKLIST), "full"),
        # Not uploaded; about a minute.
        Case("naive-milk-run", partial(_solve, "milk_run", DEFAULT_WORKLIST), "full"),
    ]
