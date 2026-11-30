"""Parse worklist files (the format in PROJECT_INSTRUCTIONS.md, "Worklist Format").

Two phases, so each error comes from the phase that owns it:

1. **Syntax:** a recursive-descent reader over a line cursor. The format is
   count-prefixed ("read N, then N lines"), which a context-free grammar
   handles awkwardly, so we read it directly. It produces a Worklist and a
   SourceMap recording which line each entity came from.
2. **Validation:** checks the rules of the warehouse (robots exist, everything
   is on the grid, pallets stay out of the zones, nothing overlaps, every SKU
   referenced is defined and has a pallet). It uses the SourceMap to point at
   the offending token.

Leniency, decided on purpose:
  - accepted: CRLF line endings, any run of spaces/tabs between fields,
    leading/trailing whitespace on a line, blank lines before the first line or
    after the last, a missing final newline
  - rejected: blank lines inside the worklist (BlankLine: they're ambiguous and may
    mean a line was deleted by accident), extra content after the last order,
    signs (+/-), decimals, comments

Line numbers in errors and in the SourceMap are always the file's real 1-based
line numbers. Skipping blank lines at either end never renumbers anything.

CLI: `python -m warehouse parse worklists/BIG_ORDER.txt` prints a summary or a diagnostic.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from warehouse import errors
from warehouse.model import Grid, Order, Pallet, Position, Robot, Worklist

_TOKEN = re.compile(r"\S+")
_UINT = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class SourceMap:
    """Real 1-based line numbers for each entity, by ID: pallets[3] is pallet 3's line.

    Built once, after the whole file has been read, so no field ever holds a placeholder.
    """

    robot_count: int
    robots: tuple[int, ...]
    capacities: tuple[int, ...]
    pallets: tuple[int, ...]
    orders: tuple[int, ...]


class _Source:
    """The text being parsed, with helpers to build located errors."""

    def __init__(self, text: str, name: str) -> None:
        self.name = name
        self.lines = text.splitlines()  # handles \n, \r\n
        # Drop trailing blank lines. Popping from the end can't renumber earlier lines.
        while self.lines and not self.lines[-1].strip():
            self.lines.pop()
        # Leading blank lines are kept (so numbering stays real) but skipped by the reader.
        self.first_line = next((i for i, ln in enumerate(self.lines, 1) if ln.strip()), 1)

    def text_of(self, line: int) -> str | None:
        return self.lines[line - 1] if 1 <= line <= len(self.lines) else None

    def spans(self, line: int) -> list[tuple[int, int]]:
        """(1-based col, length) of each whitespace-separated token on a line."""
        return [(m.start() + 1, len(m.group())) for m in _TOKEN.finditer(self.lines[line - 1])]

    def error(
        self,
        cls: type[errors.WorklistError],
        message: str,
        line: int,
        token: int | None = None,
        *,
        label: str = "",
        note: str = "",
    ) -> errors.WorklistError:
        """Build an error pointing at one token on an existing line, or at the whole line.

        Only for lines that exist; running out of lines is UnexpectedEndOfFile, built by the reader.
        """
        text = self.lines[line - 1]
        col, length = len(text) - len(text.lstrip()) + 1, len(text.strip())
        if token is not None:
            col, length = self.spans(line)[token]
        return cls(
            message, source=self.name, line=line, col=col, length=length, text=text, label=label, note=note
        )


class _Reader:
    """Phase 1: walk the file record by record."""

    def __init__(self, src: _Source) -> None:
        self.src = src
        self.next_line = src.first_line  # real 1-based number of the next unread line

    def record(self, what: str, fields: Sequence[str] | None) -> tuple[int, list[int]]:
        """Read one line of integers. `fields` names each field; None means 'one or more'."""
        line = self.next_line
        text = self.src.text_of(line)
        if text is None:
            last = len(self.src.lines)
            raise errors.UnexpectedEndOfFile(
                f"expected {what}, but the file ended",
                source=self.src.name,
                line=last + 1,
                note=f"the worklist ends after line {last}" if last else "the file is empty",
            )
        self.next_line += 1
        tokens = text.split()
        if not tokens:
            raise self.src.error(
                errors.BlankLine,
                f"expected {what}, found a blank line",
                line,
                note="blank lines are only allowed before the first line and after the last; "
                "inside the worklist, one may mean a line was deleted by accident",
            )
        # Check integers before field counts: '# robots' is better reported as "not an integer".
        values = []
        for i, tok in enumerate(tokens):
            if not _UINT.fullmatch(tok):
                name = (
                    fields[i]
                    if fields is not None and i < len(fields)
                    else "SKU"
                    if fields is None
                    else "field"
                )
                raise self.src.error(
                    errors.InvalidInteger,
                    f"expected a non-negative integer for {name}, found {tok!r}",
                    line,
                    i,
                    label="not a non-negative integer",
                )
            values.append(int(tok))
        if fields is not None and len(tokens) != len(fields):
            expected = f"{len(fields)} field{'s' * (len(fields) != 1)} ({' '.join(fields)})"
            extra = len(fields) if len(tokens) > len(fields) else None
            label = (
                "unexpected extra field"
                if extra is not None
                else f"missing: {' '.join(fields[len(tokens) :])}"
            )
            raise self.src.error(
                errors.WrongFieldCount,
                f"expected {what}: {expected}, found {len(tokens)}",
                line,
                extra,
                label=label,
            )
        return line, values

    def count(self, what: str) -> tuple[int, int]:
        line, (n,) = self.record(f"the number of {what}", [f"num_{what}"])
        return line, n

    def read(self) -> tuple[Worklist, SourceMap]:
        robot_count_line, n_robots = self.count("robots")
        robots, robot_lines = [], []
        for rid in range(n_robots):
            line, (x, y) = self.record(f"robot {rid}'s starting position", ["x", "y"])
            robots.append(Robot(rid, Position(x, y)))
            robot_lines.append(line)

        _, n_skus = self.count("skus")
        capacities, capacity_lines = [], []
        for sku in range(n_skus):
            line, (cap,) = self.record(f"the capacity of SKU {sku}", ["capacity"])
            capacities.append(cap)
            capacity_lines.append(line)

        _, n_pallets = self.count("pallets")
        pallets, pallet_lines = [], []
        for pid in range(n_pallets):
            line, (x, y, sku) = self.record(f"pallet {pid}", ["x", "y", "sku"])
            pallets.append(Pallet(pid, Position(x, y), sku))
            pallet_lines.append(line)

        _, n_orders = self.count("orders")
        orders, order_lines = [], []
        for oid in range(n_orders):
            line, skus = self.record(f"order {oid}'s SKUs", None)
            orders.append(Order(oid, tuple(skus)))
            order_lines.append(line)

        if self.src.text_of(self.next_line) is not None:
            raise self.src.error(
                errors.UnexpectedContent,
                f"unexpected content after the last of {n_orders} orders",
                self.next_line,
                note="the order count on an earlier line may be too small",
            )
        smap = SourceMap(
            robot_count=robot_count_line,
            robots=tuple(robot_lines),
            capacities=tuple(capacity_lines),
            pallets=tuple(pallet_lines),
            orders=tuple(order_lines),
        )
        return Worklist(tuple(robots), tuple(capacities), tuple(pallets), tuple(orders)), smap


def _validate(wl: Worklist, smap: SourceMap, src: _Source, grid: Grid) -> None:
    """Phase 2: raise the first rule violation, in file order within each check."""
    if not wl.robots:
        raise src.error(
            errors.NoRobots,
            "the worklist defines no robots, so no plan can exist",
            smap.robot_count,
            0,
            label="must be at least 1",
        )

    for sku, cap in enumerate(wl.sku_capacities):
        if cap < 1:
            raise src.error(
                errors.NonPositiveCapacity,
                f"SKU {sku} has capacity {cap}",
                smap.capacities[sku],
                0,
                label="must be at least 1",
            )

    def check_on_grid(what: str, p: Position, line: int) -> None:
        if grid.contains(p):
            return
        axis, limit = (0, grid.width) if not 0 <= p.x < grid.width else (1, grid.height)
        raise src.error(
            errors.OutOfBounds,
            f"{what} starts at {p}, outside the {grid.width}x{grid.height} grid",
            line,
            axis,
            label=f"{'xy'[axis]} must be in 0..{limit - 1}",
        )

    for robot in wl.robots:
        check_on_grid(f"robot {robot.id}", robot.position, smap.robots[robot.id])
    for pallet in wl.pallets:
        line = smap.pallets[pallet.id]
        check_on_grid(f"pallet {pallet.id}", pallet.position, line)
        if grid.in_zone(pallet.position):
            zone = "fulfillment" if pallet.position.y == grid.fulfillment_row else "replenishment"
            raise src.error(
                errors.PalletInZone,
                f"pallet {pallet.id} starts in the {zone} row (y={pallet.position.y})",
                line,
                1,
                label=f"pallets must start in rows 1..{grid.height - 2}",
            )
        if pallet.sku >= wl.num_skus:
            raise src.error(
                errors.UnknownSku,
                f"pallet {pallet.id} holds SKU {pallet.sku}, but {_defined_skus(wl.num_skus)}",
                line,
                2,
                label="undefined SKU",
            )

    occupied: dict[Position, tuple[str, int]] = {}
    entities = [(f"robot {r.id}", r.position, smap.robots[r.id]) for r in wl.robots]
    entities += [(f"pallet {p.id}", p.position, smap.pallets[p.id]) for p in wl.pallets]
    for what, pos, line in entities:
        if pos in occupied:
            first, first_line = occupied[pos]
            raise src.error(
                errors.Collision,
                f"{what} starts at {pos}, which {first} already occupies",
                line,
                label="occupied cell",
                note=f"{first} is defined on line {first_line}; no two entities may share a cell",
            )
        occupied[pos] = (what, line)

    for order in wl.orders:
        line = smap.orders[order.id]
        for i, sku in enumerate(order.skus):
            if sku >= wl.num_skus:
                raise src.error(
                    errors.UnknownSku,
                    f"order {order.id} asks for SKU {sku}, but {_defined_skus(wl.num_skus)}",
                    line,
                    i,
                    label="undefined SKU",
                )
            if not wl.pallets_by_sku[sku]:
                raise src.error(
                    errors.NoPalletForSku,
                    f"order {order.id} asks for SKU {sku}, but no pallet "
                    "holds it, so the order can never be fulfilled",
                    line,
                    i,
                    label="no pallet",
                )


def _defined_skus(n: int) -> str:
    if n == 0:
        return "no SKUs are defined"
    return "only SKU 0 is defined" if n == 1 else f"only SKUs 0..{n - 1} are defined"


def parse_worklist(text: str, *, source: str = "<string>", grid: Grid | None = None) -> Worklist:
    """Parse and validate worklist text. Raises a WorklistError subclass on the first problem."""
    src = _Source(text, source)
    worklist, smap = _Reader(src).read()
    _validate(worklist, smap, src, grid or Grid())
    return worklist


def load_worklist(path: str | Path, *, grid: Grid | None = None) -> Worklist:
    path = Path(path)
    return parse_worklist(path.read_text(encoding="utf-8"), source=str(path), grid=grid)


def dump_worklist(wl: Worklist) -> str:
    """Serialize back to the file format. parse_worklist(dump_worklist(wl)) == wl."""
    lines = [str(len(wl.robots))]
    lines += [f"{r.position.x} {r.position.y}" for r in wl.robots]
    lines += [str(wl.num_skus)] + [str(c) for c in wl.sku_capacities]
    lines += [str(len(wl.pallets))] + [f"{p.position.x} {p.position.y} {p.sku}" for p in wl.pallets]
    lines += [str(len(wl.orders))] + [" ".join(map(str, o.skus)) for o in wl.orders]
    return "\n".join(lines) + "\n"


def summarize(wl: Worklist) -> str:
    sizes = [len(o.skus) for o in wl.orders]
    top = ", ".join(f"SKU {s} x{n}" for s, n in Counter(wl.total_demand).most_common(5))
    caps = wl.sku_capacities

    def span(xs: Sequence[int]) -> str:
        return f"{min(xs, default=0)}..{max(xs, default=0)}"

    lines = [
        f"robots:  {len(wl.robots)}",
        f"SKUs:    {wl.num_skus} (capacity {span(caps)})",
        f"pallets: {len(wl.pallets)}",
        f"orders:  {len(wl.orders)} ({sum(sizes)} units; {span(sizes)} per order)",
    ]
    if top:
        lines.append(f"busiest: {top}")
    return "\n".join(lines)
