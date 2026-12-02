"""The comb toy: its plans must be legal on their own terms, for both layouts."""

import collections

import pytest

from fleet.analysis import comb_toy

WORKLIST = "worklists/BIG_ORDER.txt"


def replay(layout, starts, lines, orders):
    """Walk the solution: no robot enters a pallet or another robot, every pick is from a
    neighbouring pallet, and every fulfill matches a waiting order on row 0."""
    pos = dict(enumerate(starts))
    held = collections.defaultdict(collections.Counter)
    waiting = collections.Counter(tuple(sorted(o)) for o in orders)
    by_t = collections.defaultdict(list)
    for t, r, kind, cell in lines:
        by_t[t].append((r, kind, cell))
    for t in sorted(by_t):
        for r, kind, cell in by_t[t]:
            x, y = pos[r]
            if kind == "move":
                assert abs(cell[0] - x) + abs(cell[1] - y) == 1
                assert cell not in layout.pallet_at
                pos[r] = cell
            elif kind == "pick":
                assert abs(cell[0] - x) + abs(cell[1] - y) == 1
                held[r][layout.pallet_at[cell]] += 1
            else:
                assert y == 0
                key = tuple(sorted(held[r].elements()))
                assert waiting[key] > 0
                waiting[key] -= 1
                held[r].clear()
        assert len(set(pos.values())) == len(pos), f"two robots share a cell after timestep {t}"
    assert sum(waiting.values()) == 0


@pytest.mark.parametrize("kind", ["ab", "pit", "ring2"])
def test_a_short_run_is_legal(kind):
    _, caps, pallets, orders = comb_toy.read_worklist(WORKLIST)
    few = orders[:12]
    layout, starts, finish, lines, _, _ = comb_toy.solve(caps, pallets, few, kind=kind)
    replay(layout, starts, lines, few)
    assert finish == max(t for t, *_ in lines) + 1


def test_real_capacities_force_refills():
    _, caps, pallets, orders = comb_toy.read_worklist(WORKLIST)
    tiny = [min(c, 30) for c in caps]
    few = orders[:12]
    layout, starts, _, lines, _, stock = comb_toy.solve(caps=tiny, pallets=pallets, orders=few, stock=True)
    replay(layout, starts, lines, few)
    assert stock.refills > 0
    assert all(n >= 0 for n in stock.count.values())
