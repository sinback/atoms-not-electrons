"""The recorded solutions still reproduce: `python3 -m warehouse.golden check`, as part of the suite.

The fast tier always runs (it adds a second or so). The full tier takes minutes, so it runs
only with FLEET_FULL=1, the same switch the solver tests use, and in the scheduled CI job.
"""

from __future__ import annotations

import os

import pytest

from warehouse import golden


def test_the_fast_cases_reproduce_the_recorded_solutions(capsys: pytest.CaptureFixture) -> None:
    status = golden.main(["check", "--tier", "fast", "--referee"])
    assert status == 0, capsys.readouterr().out


@pytest.mark.skipif(not os.environ.get("FLEET_FULL"), reason="takes minutes; set FLEET_FULL=1")
def test_every_case_reproduces_the_recorded_solutions(capsys: pytest.CaptureFixture) -> None:
    status = golden.main(["check", "--referee"])
    assert status == 0, capsys.readouterr().out


def test_every_case_has_a_manifest_entry() -> None:
    recorded = golden.read_manifest(
        golden.MANIFEST_PATH if golden.MANIFEST_PATH.is_absolute() else golden.REPO / golden.MANIFEST_PATH
    )
    assert {c.name for c in golden.load_cases()} <= set(recorded)
