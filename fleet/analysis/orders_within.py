"""How many orders a lane stocked with only some SKUs could complete on its own.

    PYTHONPATH=src python3 -m fleet.analysis.orders_within

A robot can fulfill only when its storage matches a whole order, so a lane that lacks any of
an order's SKUs can't finish that order alone. Counts, for the top N SKUs by total demand and
for the three-pallet and two-pallet SKUs, the orders whose SKUs all lie inside the set.
"""

from __future__ import annotations

import argparse
from collections import Counter

from warehouse import load_worklist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet.analysis.orders_within", description=__doc__.splitlines()[0])
    parser.add_argument("--worklist", default="worklists/BIG_ORDER.txt")
    args = parser.parse_args(argv)

    wl = load_worklist(args.worklist)
    orders = [set(order.skus) for order in wl.orders]
    sizes = [len(o) for o in orders]
    mean = sum(sizes) / len(sizes)
    print(f"{len(orders)} orders, distinct SKUs per order: mean {mean:.1f}, fewest {min(sizes)}")
    by_demand = sorted(range(len(wl.sku_capacities)), key=lambda s: -wl.total_demand[s])
    for n in (45, 60, 75, 85, 90, 95, len(by_demand)):
        top = set(by_demand[:n])
        print(f"top {n:3} SKUs by demand: {sum(o <= top for o in orders):4} orders complete")
    copies = Counter(p.sku for p in wl.pallets)
    for k, name in ((3, "three-pallet"), (2, "two-pallet")):
        skus = {s for s, c in copies.items() if c == k}
        print(f"only the {len(skus)} {name} SKUs: {sum(o <= skus for o in orders)} orders complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
