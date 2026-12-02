"""The ring solver, as far as it goes: picking on a staged worklist with endless stock."""

import subprocess
from pathlib import Path

import pytest

from fleet import rings
from warehouse import dump_worklist, load_worklist
from warehouse.model import Worklist

BIG = load_worklist("worklists/BIG_ORDER.txt")
CLI = Path("vendor/ti-testbench/cli.mjs")


@pytest.mark.parametrize("n", [1, 2])
def test_layout_gives_every_ring_every_sku(n):
    lay = rings.lay_out(BIG, rings.Tuning(rings=n))
    assert len(lay.slot_sku) == (100 if n == 1 else 175)
    for reach in lay.reach:
        assert set(reach) == set(range(BIG.num_skus))
        for stand, cell in reach.values():
            assert abs(stand[0] - cell[0]) == 1 and stand[1] == cell[1]
            assert stand not in lay.slot_sku
    assert not set(lay.staging) & set(lay.slot_sku)


@pytest.mark.parametrize("n", [1, 2])
def test_staged_worklist_keeps_every_pallet_and_fills_every_slot(n):
    tuning = rings.Tuning(rings=n)
    wl = rings.staged(BIG, tuning)
    assert sorted(p.sku for p in wl.pallets) == sorted(p.sku for p in BIG.pallets)
    assert len({tuple(p.position) for p in wl.pallets}) == len(wl.pallets)
    at = {tuple(p.position): p.sku for p in wl.pallets}
    assert all(at[cell] == s for cell, s in rings.lay_out(BIG, tuning).slot_sku.items())


@pytest.mark.parametrize("n", [1, 2])
def test_a_short_endless_run_passes_the_referee(n, tmp_path):
    tuning = rings.Tuning(rings=n, endless=True)
    wl = rings.staged(BIG, tuning)
    wl = Worklist(wl.robots, wl.sku_capacities, wl.pallets, wl.orders[:25])
    solver = rings.Solver(wl, tuning, rings.lay_out(BIG, tuning))
    solver.solve()
    assert solver.fulfilled == 25
    (tmp_path / "wl.txt").write_text(dump_worklist(wl))
    (tmp_path / "sol.txt").write_text(solver.fleet.solution_text())
    done = subprocess.run(
        ["node", str(CLI), str(tmp_path / "sol.txt"), str(tmp_path / "wl.txt")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert f'"score": {solver.done_at}' in done.stdout, done.stdout


def test_real_stock_runs_out_without_refills():
    tuning = rings.Tuning(rings=1)
    solver = rings.Solver(rings.staged(BIG, tuning), tuning)
    with pytest.raises(RuntimeError, match="stuck"):
        solver.solve()
    assert 0 < solver.fulfilled < 1000
    assert min(solver.stock) >= 0
