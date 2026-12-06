"""Style B, the supermarket: haul one pallet of every SKU to the top, then never leave.

Setup: one robot drags a pallet of each SKU into a shelf around row 1, the "lane":

    row 0   P.PP.PP.PP. ...   40 pallets; every third cell is a gap the robot fulfills from
    row 1   ...........       the lane: the robot walks here, picking from rows 0 and 2
    row 2   PPPPPPP..PPPPPP   58 pallets; the 2-wide gap in the middle is the lane's exit
    row 3         P  P        the 2 rarest SKUs sit just below the exit

Then, per order, the robot sweeps the lane once, picks, steps into a row-0 gap and
fulfills. It only leaves to refill a pallet that ran dry (the same rule as the milk run).

Why this shape: a docked pallet keeps its offset from the robot, and a pallet in the
racks can only be docked from the aisle, so it hangs off the robot's left or right.
(The robot could undock and re-dock from another side; this solver never does. See
docs/design/docking-geometry.md.) Every shelf cell is next to a cell the robot can stand in:
row 2 is filled from both ends towards the exit, and each row-0 pallet touches a gap.
Popular SKUs go in row 2 (a refill from there is a straight drop to the bottom row)
and near the middle (every sweep passes them anyway).
"""

from __future__ import annotations

from naive.engine import Cell, Driver, NoRoute
from warehouse.model import Worklist

EXIT = (29, 30)  # the columns left empty in row 2


def shelf_slots(width: int) -> list[tuple[Cell, int]]:
    """Shelf cells, best first, each with the side the robot must stand on to place it (+1 = right)."""

    def central(slot: tuple[Cell, int]) -> float:
        return abs(slot[0][0] - (width - 1) / 2)

    row2 = [((x, 2), 1 if x < EXIT[0] else -1) for x in range(width) if x not in EXIT]
    # Pattern P.P repeated: the pallet at 3k has its gap on the right, the one at 3k+2 on the left.
    row0 = [((x, 0), 1 if x % 3 == 0 else -1) for x in range(width) if x % 3 != 1]
    spare = [((EXIT[0] - 1, 3), 1), ((EXIT[1] + 1, 3), -1)]
    return [*sorted(row2, key=central), *sorted(row0, key=central), *spare]


def build_shelf(d: Driver, wl: Worklist) -> None:
    def aisle_side(pallet: int) -> int:
        """+1 if the robot reaches this rack pallet from its right, -1 if from its left."""
        x, y = d.pallet_pos[pallet]
        return 1 if d.free((x + 1, y)) else -1

    # Most-demanded SKUs get the best slots. A slot only takes a pallet that hangs off the right side.
    slots = shelf_slots(d.grid.width)
    plan: list[tuple[Cell, int, int]] = []  # (slot, side, pallet)
    for sku in sorted(wl.total_demand, key=lambda s: -wl.total_demand[s]):
        for slot, side in slots:
            fits = [p.id for p in wl.pallets_by_sku[sku] if aisle_side(p.id) == side]
            if fits:
                # Of the SKU's pallets that fit, take the one nearest the slot.
                pallet = min(
                    fits, key=lambda p: abs(d.pallet_pos[p][0] - slot[0]) + abs(d.pallet_pos[p][1] - slot[1])
                )
                plan.append((slot, side, pallet))
                slots.remove((slot, side))
                break
        else:
            raise NoRoute(f"no shelf slot fits SKU {sku}")

    # Row 2 fills outside-in, so the cell the robot stands in is still empty; then row 0, then the spares.
    def build_order(job: tuple[Cell, int, int]) -> tuple[int, int]:
        (x, y), _, _ = job
        return ({2: 0, 0: 1, 3: 2}[y], -abs(x - EXIT[0]) if y == 2 else x)

    for (x, y), side, pallet in sorted(plan, key=build_order):
        px, py = d.pallet_pos[pallet]
        d.walk_to(lambda c, px=px, py=py, side=side: c == (px + side, py))
        d.dock(pallet)
        path = d.drag_route(pallet, d.pos, lambda c, x=x, y=y, side=side: c == (x + side, y))
        if path is None:
            raise NoRoute(f"can't bring pallet {pallet} to shelf cell {(x, y)}")
        d.drag(pallet, path)
        d.undock(pallet)


def solve(wl: Worklist) -> Driver:
    d = Driver(wl)
    build_shelf(d, wl)
    shelf = {d.pallet_sku[p]: p for cell, p in d.pallet_at.items() if cell[1] <= 3}
    for order in wl.orders:
        # One sweep along the lane, starting from whichever end of the order is nearer.
        stops = sorted(order.demand, key=lambda sku: d.pallet_pos[shelf[sku]][0])
        first, last = d.pallet_pos[shelf[stops[0]]][0], d.pallet_pos[shelf[stops[-1]]][0]
        if abs(d.pos[0] - last) < abs(d.pos[0] - first):
            stops.reverse()
        for sku in stops:
            d.walk_beside(shelf[sku])
            d.take(shelf[sku], order.demand[sku])
        d.fulfill()
    return d
