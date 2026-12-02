"""The ring solver, as far as it goes: picking on a staged worklist with endless stock."""

import json
import random
import subprocess
from pathlib import Path

import pytest

from fleet import checkpoint, rings
from fleet.core import Chain, Fleet
from warehouse import dump_worklist, load_worklist
from warehouse.model import Worklist

BIG = load_worklist("worklists/BIG_ORDER.txt")
CLI = Path("vendor/ti-testbench/cli.mjs")


@pytest.mark.parametrize("n", [1, 2])
def test_layout_gives_every_ring_what_it_can(n):
    lay = rings.lay_out(BIG, rings.Tuning(rings=n))
    # One ring: every SKU once, and the doubled SKUs twice. Two rings: 99 slots each (the top
    # slot of each outer column that faces the gap stays empty) and two at the top of the gap.
    assert len(lay.slot_sku) == (100 + rings.Tuning().doubles if n == 1 else 99 + 99 + 2)
    assert len(lay.doubles) == (rings.Tuning().doubles if n == 1 else 0)
    singles = {s for s in range(BIG.num_skus) if len(BIG.pallets_by_sku[s]) == 1}
    assert set(lay.shared.values()) <= singles and len(lay.shared) == (0 if n == 1 else 2)
    for ring in range(n):
        skus = {s for cell, s in lay.slot_sku.items() if lay.ring_of[cell] in (ring, -1)}
        # Ring A reaches everything; ring B everything but the one single that stands in ring A.
        missing = singles - set(lay.shared.values()) if ring == 1 else set()
        assert skus == set(range(BIG.num_skus)) - missing
    for cell in lay.slot_sku:
        stand = lay.stand[cell]
        assert stand not in lay.slot_sku
        if cell in lay.shared:  # picked from the row above the rings, from directly above or below
            assert stand == (cell[0], 1)
        else:
            assert abs(stand[0] - cell[0]) == 1 and stand[1] == cell[1]
    assert not set(lay.pockets) & set(lay.slot_sku)
    standing = {}
    for s in lay.slot_sku.values():
        standing[s] = standing.get(s, 0) + 1
    assert all(k <= len(BIG.pallets_by_sku[s]) for s, k in standing.items())
    lots = {c for lot in lay.lots.values() for c in lot}
    assert not lots & set(lay.slot_sku)
    assert all(c in lay.push_from for c in (*lay.slot_sku, *lots, *lay.dump))


@pytest.mark.parametrize("n", [1, 2])
def test_staged_worklist_keeps_every_pallet_and_fills_every_slot(n):
    tuning = rings.Tuning(rings=n)
    wl = rings.staged(BIG, tuning)
    assert sorted(p.sku for p in wl.pallets) == sorted(p.sku for p in BIG.pallets)
    assert len({tuple(p.position) for p in wl.pallets}) == len(wl.pallets)
    at = {tuple(p.position): p.sku for p in wl.pallets}
    assert all(at[cell] == s for cell, s in rings.lay_out(BIG, tuning).slot_sku.items())


def referee_score(solver, tmp_path):
    (tmp_path / "wl.txt").write_text(dump_worklist(solver.referee_worklist()))
    (tmp_path / "sol.txt").write_text(solver.fleet.solution_text())
    done = subprocess.run(
        ["node", str(CLI), str(tmp_path / "sol.txt"), str(tmp_path / "wl.txt")],
        capture_output=True,
        text=True,
        check=False,
    )
    return json.loads(done.stdout)


def some_orders(tuning, count):
    wl = rings.staged(BIG, tuning)
    return Worklist(wl.robots, wl.sku_capacities, wl.pallets, wl.orders[:count])


@pytest.mark.parametrize("n", [1, 2])
def test_a_short_endless_run_passes_the_referee(n, tmp_path):
    tuning = rings.Tuning(rings=n, endless=True)
    solver = rings.Solver(some_orders(tuning, 25), tuning, rings.lay_out(BIG, tuning))
    solver.solve()
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_one_ring_refills_its_outer_columns(tmp_path):
    """Real stock in the outer columns: spares come in, empties go to the bottom row, and the
    referee agrees with every pick. The enclosed columns are endless here, to keep it short."""
    tuning = rings.Tuning(rings=1, inner_endless=True)
    solver = rings.Solver(some_orders(tuning, 200), tuning, rings.lay_out(BIG, tuning))
    solver.solve()
    assert solver.brought > 5 and solver.taken > 15 and solver.mid_lap > 15
    assert solver.straight_back > 5  # doubled SKUs' pallets come back to their own slots
    assert min(solver.stock) >= 0
    doubles = solver.lay.doubles
    for side, free in solver.slot_free.items():  # each side keeps its number of empty slots
        standing_twice = sum(
            len(ps) - 1
            for s, ps in solver.by_ring[0].items()
            if s not in doubles and solver.side.get(ps[0]) == side
        )
        assert len(free) + standing_twice == 2
    for s in doubles:
        assert len(solver.by_ring[0][s]) == 2
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_enclosed_columns_are_replaced(tmp_path):
    """Tiny capacities for the enclosed SKUs, so that a short run has to dig some out."""
    tuning = rings.Tuning(rings=1)
    lay = rings.lay_out(BIG, tuning)
    enclosed = {s for c, s in lay.slot_sku.items() if c not in lay.open_side}
    caps = tuple(min(c, 40) if s in enclosed else c for s, c in enumerate(BIG.sku_capacities))
    wl = rings.staged(Worklist(BIG.robots, BIG.sku_capacities, BIG.pallets, BIG.orders), tuning)
    wl = Worklist(wl.robots, caps, wl.pallets, wl.orders[:200])
    solver = rings.Solver(wl, tuning, lay)
    solver.solve()
    assert solver.dug > 30
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_two_rings_refill_there_and_back(tmp_path):
    """Two rings with real stock: low pallets go to the bottom row and come straight back,
    including some from the enclosed columns, and the referee agrees with all of it."""
    tuning = rings.Tuning(rings=2)
    lay = rings.lay_out(BIG, tuning)
    # Small capacities, and smaller still for the enclosed SKUs, so that a short run has to
    # refill from both kinds of column.
    enclosed = {
        s
        for c, s in lay.slot_sku.items()
        if c not in lay.open_side and c not in lay.shared and c[1] > rings.TOP + 4
    }
    caps = tuple(min(c, 15 if s in enclosed else 60) for s, c in enumerate(BIG.sku_capacities))
    wl = rings.staged(BIG, tuning)
    wl = Worklist(wl.robots, caps, wl.pallets, wl.orders[:150])
    solver = rings.Solver(wl, tuning, lay)
    solver.solve()
    # (This test once caught two robots planning to move the same pallet: one to refill it,
    # one to set it aside while it reached the enclosed pallet behind.)
    assert solver.there_and_back > 20 and solver.dug > 0 and solver.mid_lap > 10
    assert min(solver.stock) >= 0
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_two_rings_setup_clears_the_rack_under_them(tmp_path):
    tuning = rings.Tuning(rings=2)
    wl = Worklist(BIG.robots, BIG.sku_capacities, BIG.pallets, BIG.orders[:10])
    solver = rings.Solver(wl, tuning, rings.lay_out(BIG, tuning))
    under = [p.id for p in BIG.pallets if rings.in_footprint(solver.lay, tuple(p.position))]
    assert len(under) > 30  # the last rack, down to just below the rings
    solver.solve()
    assert not solver.jobs
    for p in under:  # each is in a slot or out of the way
        cell = solver.fleet.pallet_cell[p]
        assert cell in solver.lay.slot_sku or not rings.in_footprint(solver.lay, cell)
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report
    # Nearly every slot was filled two at a time, by a robot with a pallet on each side.
    assert solver.pairs > 80
    wrong_way = sum(
        solver.nat[solver.pallet_for[cell]] != cell[0] - solver.lay.stand[cell][0]
        for cell in solver.lay.slot_sku
        if cell not in solver.lay.shared
    )
    assert wrong_way <= 5


def test_setup_from_the_real_start_passes_the_referee(tmp_path):
    """The plain setup: every pallet `targets` names is hauled from its rack, then picking
    starts. Checked against the real worklist, with nothing pretended."""
    tuning = rings.Tuning(rings=1)
    wl = Worklist(BIG.robots, BIG.sku_capacities, BIG.pallets, BIG.orders[:20])
    solver = rings.Solver(wl, tuning, rings.lay_out(BIG, tuning))
    assert len(solver.jobs) > 140
    solver.solve()
    assert not solver.jobs and solver.hauled > 140
    moved = rings.targets(BIG, solver.lay)
    assert all(solver.fleet.pallet_cell[p] == cell for p, cell in moved.items() if p in solver.place)
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_no_single_pallet_sku_that_runs_out_stands_in_an_enclosed_column():
    lay = rings.lay_out(BIG, rings.Tuning(rings=1))
    for cell, s in lay.slot_sku.items():
        if len(BIG.pallets_by_sku[s]) == 1 and BIG.total_demand[s] > BIG.sku_capacities[s]:
            assert cell in lay.open_side


@pytest.mark.parametrize(("kind", "allowed"), [(Chain, True), (rings.RingChain, False)])
def test_a_pallet_may_not_leave_a_cell_as_another_arrives(kind, allowed):
    """The referee loses track of a dragged pallet that enters a cell in the timestep another
    dragged pallet leaves it. `Chain` only stops whoever plans second from arriving;
    `RingChain` also stops whoever plans second from leaving."""
    fleet = Fleet(robot_cell=[(8, 5), (10, 3)], free_at=[0, 0], pallet_cell=[(9, 5), (10, 4)])
    first = kind(fleet, 0, 0)
    first.dock(0)
    first.wait(1)
    first.walk_to((9, 5))  # its pallet arrives at (10, 5) in state 3
    first.commit()
    second = kind(fleet, 1, 0)
    second.dock(1)
    second.walk_to((10, 4))  # its pallet is at (10, 5) in state 2
    assert second.t == 2
    assert second._can_be_at((11, 4), 3, (10, 4)) is allowed  # and would leave it in state 3


@pytest.mark.parametrize("engine", ["original", "readable"])
@pytest.mark.parametrize(
    ("scene", "error"),
    [("arrives-first", "timestep 3: error U: no pallet at undock target"), ("leaves-first", None)],
)
def test_the_referee_loses_a_pallet_that_arrives_as_another_leaves(scene, error, engine):
    """Pins docs/notes/referee-loses-a-pallet.md: the same two moves pass or fail later
    depending on which robot has the lower id."""
    notes = Path("docs/notes/referee-loses-a-pallet")
    done = subprocess.run(
        [
            "node",
            str(CLI),
            str(notes / f"{scene}_solution.txt"),
            str(notes / f"{scene}_worklist.txt"),
            "--engine",
            engine,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert json.loads(done.stdout)["error"] == error


# -- the checkpoint search's contract (fleet/checkpoint.py) --------------------------------


def small(tuning, orders=30, staged=True):
    wl = rings.staged(BIG, tuning) if staged else BIG
    wl = Worklist(wl.robots, wl.sku_capacities, wl.pallets, wl.orders[:orders])
    return rings.Solver(wl, tuning, rings.lay_out(BIG, tuning))


def test_a_run_stopped_and_carried_on_is_the_same_run():
    tuning = rings.Tuning(rings=2)
    straight = small(tuning)
    straight.solve()
    stopping = small(tuning)
    for until in (100, 250, 251, 600):
        assert stopping.advance(until) and (stopping.now >= until or stopping.finished())
    assert stopping.advance()
    assert stopping.solution_text() == straight.solution_text()


def test_a_restored_snapshot_replays_exactly_and_more_than_once():
    tuning = rings.Tuning(rings=2)
    solver = small(tuning)
    assert solver.advance(300)
    snap = solver.snapshot()
    solver.advance()
    first = solver.solution_text()
    for _ in range(2):
        solver.restore(snap)
        assert solver.now >= 300 and not solver.finished()
        solver.advance()
        assert solver.solution_text() == first


@pytest.mark.parametrize("nudge", [("nap", 2, 8), ("rank", 1), ("no_job", 2)])
def test_a_nudge_changes_the_run_and_a_solver_built_with_it_reproduces_it(nudge, tmp_path):
    tuning = rings.Tuning(rings=2)
    plain = small(tuning)
    plain.solve()
    nudged = small(tuning)
    nudged.advance(200)
    at = nudged.now
    nudged.apply(nudge)
    nudged.advance()
    if nudge[0] != "no_job":  # a run this short has no refill job to leave out
        assert nudged.solution_text() != plain.solution_text()
    replay = small(rings.Tuning(rings=2, nudges=((at, nudge),)))
    replay.solve()
    assert replay.solution_text() == nudged.solution_text()
    report = referee_score(replay, tmp_path)
    assert report["completed"] and report["score"] == replay.done_at, report


def test_setup_only_stops_when_the_last_haul_is_planned_and_scores_when_it_ends():
    tuning = rings.Tuning(rings=2, setup_only=True)
    solver = small(tuning, orders=5, staged=False)
    solver.solve()
    assert solver.finished() and not solver.jobs
    assert solver.fulfilled == 0
    assert solver.score() == solver.setup_done_at > 1000


def test_the_checkpoint_search_runs_on_a_ring_solver_and_its_plan_replays():
    tuning = rings.Tuning(rings=2)
    result = checkpoint.improve(small(tuning), [], seconds=6, rng=random.Random(1), every=200)
    assert result.trials > 0
    replay = small(rings.Tuning(rings=2, nudges=tuple(result.plan)))
    replay.solve()
    assert replay.solution_text() == result.solution and replay.score() == result.score


def test_a_two_cell_gap_takes_two_singles_and_still_passes_the_referee(tmp_path):
    """sinback's idea: the rings one column closer. The gap's two columns are each one
    single's way down, so two singles stand there and the other three stay in ring A."""
    tuning = rings.Tuning(rings=2, gap=2)
    lay = rings.lay_out(BIG, tuning)
    assert lay.up[0] + 5 == lay.down[1]  # outer column, two cells of gap, outer column
    assert len(lay.shared) == 2 and {cell[1] for cell in lay.shared} == {rings.TOP}
    caps = tuple(min(c, 60) for c in BIG.sku_capacities)
    wl = rings.staged(BIG, tuning)
    wl = Worklist(wl.robots, caps, wl.pallets, wl.orders[:150])
    solver = rings.Solver(wl, tuning, lay)
    solver.solve()
    assert solver.there_and_back > 20
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_a_three_cell_gap_takes_four_singles_and_still_passes_the_referee(tmp_path):
    """The wider gap, no longer the default: its middle column is the way down for the two
    singles that stand on row 0."""
    tuning = rings.Tuning(rings=2, gap=3)
    lay = rings.lay_out(BIG, tuning)
    assert lay.up[0] + 6 == lay.down[1]
    assert len(lay.shared) == 4 and {cell[1] for cell in lay.shared} == {0, rings.TOP}
    wl = Worklist(BIG.robots, BIG.sku_capacities, BIG.pallets, BIG.orders[:10])
    solver = rings.Solver(wl, tuning, lay)
    solver.solve()
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_a_staged_worklist_needs_the_real_layout():
    """The layout depends on which way pallets face in their racks, which a staged worklist
    no longer shows. Given the real layout, a staged solver has nothing to haul."""
    tuning = rings.Tuning(rings=2)
    lay = rings.lay_out(BIG, tuning)
    assert not rings.Solver(rings.staged(BIG, tuning), tuning, lay).jobs


def test_rings_one_column_east_set_up_and_pass_the_referee(tmp_path):
    """With ring A moved east there is no strip of three free columns beside the rings for
    the east-facing pallets cleared from under them, so they wait below the racks. (They
    once waited where a robot stands to reach the next rack, and setup never finished.)"""
    tuning = rings.Tuning(rings=2)
    lay = rings.lay_out(BIG, tuning)
    assert lay.down[0] == 45  # the default position, with a two-cell gap
    assert {y for _, y in lay.hold[-1]} == {34, 36, 38}
    wl = Worklist(BIG.robots, BIG.sku_capacities, BIG.pallets, BIG.orders[:10])
    solver = rings.Solver(wl, tuning, lay)
    solver.solve()
    assert not solver.jobs
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report


def test_rings_one_column_west_of_the_default_still_set_up(tmp_path):
    """The position that was the default before: there the east-facing cleared pallets wait
    in a column east of ring B."""
    tuning = rings.Tuning(rings=2, x0=44)
    lay = rings.lay_out(BIG, tuning)
    assert len({x for x, _ in lay.hold[-1]}) == 1
    wl = Worklist(BIG.robots, BIG.sku_capacities, BIG.pallets, BIG.orders[:10])
    solver = rings.Solver(wl, tuning, lay)
    solver.solve()
    report = referee_score(solver, tmp_path)
    assert report["completed"] and report["score"] == solver.done_at, report
