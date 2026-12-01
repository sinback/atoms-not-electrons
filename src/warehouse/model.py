"""Immutable domain model for a parsed worklist.

IDs are implicit in the file format: robots, pallets and orders are numbered
0, 1, 2, ... in the order they appear, and SKU k's capacity is the k-th
capacity line. We make them explicit here so nothing downstream has to
re-derive them from list positions.

This is the worklist's *initial layout*, not live warehouse state: robots and
pallets move, and pallet counts change, during a run. The simulator tracks
that state separately, so `frozen` here means "the input never changes", not
"pallets never move".

Frozen dataclasses freeze only their fields, not the objects inside them. So
every derived value we cache is itself read-only (tuples, or MappingProxyType
views over dicts). Otherwise a caller could mutate the shared cached object.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from types import MappingProxyType
from typing import NamedTuple


class Position(NamedTuple):
    x: int
    y: int

    def __str__(self) -> str:
        return f"({self.x}, {self.y})"


@dataclass(frozen=True)
class Grid:
    """The warehouse floor.

    The file format doesn't encode its size; `PROJECT_INSTRUCTIONS.md` fixes it at 60x40.
    """

    width: int = 60
    height: int = 40

    @property
    def fulfillment_row(self) -> int:
        return 0

    @property
    def replenishment_row(self) -> int:
        return self.height - 1

    def contains(self, p: Position) -> bool:
        return 0 <= p.x < self.width and 0 <= p.y < self.height

    def in_zone(self, p: Position) -> bool:
        """True on the fulfillment (top) or replenishment (bottom) row."""
        return p.y in (self.fulfillment_row, self.replenishment_row)


@dataclass(frozen=True)
class Robot:
    id: int
    position: Position


@dataclass(frozen=True)
class Pallet:
    id: int
    position: Position  # where it starts; docking moves it during a run
    # Fixed for the whole run. PROJECT_INSTRUCTIONS.md says a pallet carries one SKU
    # and replenishment restores it, and the official testbench's rules engine confirms
    # this reading: no action ever changes a pallet's `sku`, and a refill resets its
    # count to its own `maxCount`, set once from its SKU's capacity (see `applyAction`
    # and `stepTimestep` in vendor/ti-testbench/testbench.mjs). Re-stocking an empty
    # pallet with a different SKU isn't in the rules. (A possible stretch goal, if the
    # Tutor Intelligence team is interested.)
    sku: int


@dataclass(frozen=True)
class Order:
    id: int
    skus: tuple[int, ...]  # as listed in the file; repeats mean quantity > 1

    @cached_property  # safe: frozen fields can't make it stale, and the value is read-only
    def demand(self) -> Mapping[int, int]:
        """SKU -> quantity. A robot's storage must equal this exactly to fulfill the order.

        Read-only. Use Counter(order.demand) for Counter arithmetic.
        """
        return MappingProxyType(Counter(self.skus))


@dataclass(frozen=True)
class Worklist:
    robots: tuple[Robot, ...]
    sku_capacities: tuple[int, ...]  # index = SKU id; also each pallet's initial count
    pallets: tuple[Pallet, ...]
    orders: tuple[Order, ...]

    @property
    def num_skus(self) -> int:
        return len(self.sku_capacities)

    # Cached mappings are MappingProxyType views: read-only, so no caller can corrupt the
    # shared cache. Once we require a Python with a built-in frozendict (PEP 814, proposed
    # for 3.15), that would express this more directly.
    @cached_property  # safe: frozen fields can't make it stale, and the value is read-only
    def pallets_by_sku(self) -> Mapping[int, tuple[Pallet, ...]]:
        by_sku: dict[int, list[Pallet]] = {sku: [] for sku in range(self.num_skus)}
        for pallet in self.pallets:
            by_sku[pallet.sku].append(pallet)
        return MappingProxyType({sku: tuple(pallets) for sku, pallets in by_sku.items()})

    @cached_property  # safe: frozen fields can't make it stale, and the value is read-only
    def total_demand(self) -> Mapping[int, int]:
        """SKU -> units needed across all orders. Read-only; wrap in Counter() for Counter methods."""
        total: Counter[int] = Counter()
        for order in self.orders:
            total.update(order.skus)
        return MappingProxyType(total)
