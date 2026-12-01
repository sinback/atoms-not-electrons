"""Style A, the milk run: one robot, one order at a time, pallets stay where they are.

For each order (in file order) the robot walks to the nearest pallet that holds
something it still needs, picks, and repeats; then it walks to the top row and fulfills.
A pallet that runs dry is dragged to the bottom row and back straight away.
"""

from __future__ import annotations

from naive.engine import Driver
from warehouse.model import Worklist


def solve(wl: Worklist) -> Driver:
    d = Driver(wl)
    for order in wl.orders:
        need = dict(order.demand)
        while need:
            dist = d.distances()
            # Nearest pallet of any SKU we still need. Every pallet has stock (see Driver.take).
            _, pallet = min(
                (min(dist.get(c, 10**9) for c in d.neighbours(d.pallet_pos[p.id])), p.id)
                for sku in need
                for p in wl.pallets_by_sku[sku]
            )
            d.walk_beside(pallet)
            sku = d.pallet_sku[pallet]
            d.take(pallet, need.pop(sku))
        d.fulfill()
    return d
