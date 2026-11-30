"""Property-based tests: generate random *valid* worklists, then check invariants.

1. Round trip: parse(dump(w)) == w for any valid worklist.
2. Single-fault mutations: break exactly one thing, and the parser reports
   exactly that error type, on exactly that line.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from warehouse import errors
from warehouse.model import Grid, Order, Pallet, Position, Robot, Worklist
from warehouse.parser import dump_worklist, parse_worklist

GRID = Grid()


@st.composite
def worklists(draw: st.DrawFn) -> Worklist:
    """Small but structurally complete warehouses that satisfy every validation rule."""
    n_robots = draw(st.integers(1, 5))
    n_skus = draw(st.integers(1, 6))
    n_pallets = draw(st.integers(n_skus, n_skus + 6))  # at least one pallet per SKU (see below)

    # Unique cells: robots anywhere, pallets off the zone rows.
    pallet_cells = draw(
        st.lists(
            st.builds(Position, st.integers(0, GRID.width - 1), st.integers(1, GRID.height - 2)),
            min_size=n_pallets,
            max_size=n_pallets,
            unique=True,
        )
    )
    robot_cells = draw(
        st.lists(
            st.builds(Position, st.integers(0, GRID.width - 1), st.integers(0, GRID.height - 1)).filter(
                lambda p: p not in pallet_cells
            ),
            min_size=n_robots,
            max_size=n_robots,
            unique=True,
        )
    )
    # Every SKU gets at least one pallet, so any order is satisfiable; the rest are random.
    skus_for_pallets = list(range(n_skus)) + draw(
        st.lists(st.integers(0, n_skus - 1), min_size=n_pallets - n_skus, max_size=n_pallets - n_skus)
    )
    capacities = draw(st.lists(st.integers(1, 300), min_size=n_skus, max_size=n_skus))
    orders = draw(st.lists(st.lists(st.integers(0, n_skus - 1), min_size=1, max_size=8), max_size=6))

    return Worklist(
        robots=tuple(Robot(i, p) for i, p in enumerate(robot_cells)),
        sku_capacities=tuple(capacities),
        pallets=tuple(
            Pallet(i, p, s) for i, (p, s) in enumerate(zip(pallet_cells, skus_for_pallets, strict=True))
        ),
        orders=tuple(Order(i, tuple(skus)) for i, skus in enumerate(orders)),
    )


def robot_line(wl: Worklist, rid: int) -> int:
    return 2 + rid


def pallet_line(wl: Worklist, pid: int) -> int:
    return 1 + len(wl.robots) + 1 + wl.num_skus + 1 + 1 + pid


def order_line(wl: Worklist, oid: int) -> int:
    return pallet_line(wl, len(wl.pallets)) + 1 + oid


def replace_line(text: str, line: int, new: str) -> str:
    lines = text.splitlines()
    lines[line - 1] = new
    return "\n".join(lines) + "\n"


@settings(max_examples=200)
@given(worklists())
def test_round_trip(wl: Worklist) -> None:
    assert parse_worklist(dump_worklist(wl)) == wl


@given(worklists(), st.data())
def test_robot_moved_off_grid(wl: Worklist, data: st.DataObject) -> None:
    rid = data.draw(st.integers(0, len(wl.robots) - 1))
    x = data.draw(st.integers(GRID.width, 10_000))
    text = replace_line(dump_worklist(wl), robot_line(wl, rid), f"{x} {wl.robots[rid].position.y}")
    with pytest.raises(errors.OutOfBounds) as info:
        parse_worklist(text)
    assert info.value.line == robot_line(wl, rid)


@given(worklists(), st.data())
def test_pallet_moved_into_a_zone(wl: Worklist, data: st.DataObject) -> None:
    pid = data.draw(st.integers(0, len(wl.pallets) - 1))
    y = data.draw(st.sampled_from([GRID.fulfillment_row, GRID.replenishment_row]))
    p = wl.pallets[pid]
    occupied = {r.position for r in wl.robots} | {q.position for q in wl.pallets}
    if Position(p.position.x, y) in occupied:  # moving there would also collide: not a single fault
        return
    text = replace_line(dump_worklist(wl), pallet_line(wl, pid), f"{p.position.x} {y} {p.sku}")
    with pytest.raises(errors.PalletInZone) as info:
        parse_worklist(text)
    assert info.value.line == pallet_line(wl, pid)


@given(worklists(), st.data())
def test_order_asks_for_undefined_sku(wl: Worklist, data: st.DataObject) -> None:
    if not wl.orders:
        return
    oid = data.draw(st.integers(0, len(wl.orders) - 1))
    bad = data.draw(st.integers(wl.num_skus, 10_000))
    skus = [*wl.orders[oid].skus, bad]
    text = replace_line(dump_worklist(wl), order_line(wl, oid), " ".join(map(str, skus)))
    with pytest.raises(errors.UnknownSku) as info:
        parse_worklist(text)
    assert (info.value.line, info.value.col) == (
        order_line(wl, oid),
        len(" ".join(map(str, skus[:-1]))) + 2,
    )


@given(worklists(), st.data())
def test_two_robots_share_a_cell(wl: Worklist, data: st.DataObject) -> None:
    if len(wl.robots) < 2:
        return
    a, b = sorted(
        data.draw(st.lists(st.integers(0, len(wl.robots) - 1), min_size=2, max_size=2, unique=True))
    )
    pos = wl.robots[a].position
    text = replace_line(dump_worklist(wl), robot_line(wl, b), f"{pos.x} {pos.y}")
    with pytest.raises(errors.Collision) as info:
        parse_worklist(text)
    assert info.value.line == robot_line(wl, b)


@given(worklists(), st.data())
def test_truncation_anywhere_is_unexpected_eof(wl: Worklist, data: st.DataObject) -> None:
    lines = dump_worklist(wl).splitlines()
    keep = data.draw(st.integers(0, len(lines) - 1))
    with pytest.raises(errors.UnexpectedEndOfFile):
        parse_worklist("\n".join(lines[:keep]))
