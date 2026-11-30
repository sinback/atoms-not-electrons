"""Worklist parser: the real input, the invalid fixtures, and one test per error path."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from warehouse import errors
from warehouse.__main__ import main
from warehouse.model import Grid, Position
from warehouse.parser import (
    _Reader,
    _Source,
    dump_worklist,
    load_worklist,
    parse_worklist,
    summarize,
)

REPO = Path(__file__).resolve().parents[1]
BIG_ORDER = REPO / "worklists/BIG_ORDER.txt"
INVALID = REPO / "worklists/invalid"

# The minimal valid worklist from worklists/invalid/README.md. Most tests below
# change exactly one line of it, mirroring the one-fault rule for fixtures.
MINIMAL_LINES = ["1", "5 5", "1", "10", "1", "10 10 0", "1", "0"]


def minimal(**replace: str) -> str:
    """MINIMAL with some 1-based lines replaced: minimal(L2="60 5")."""
    lines = list(MINIMAL_LINES)
    for key, value in replace.items():
        lines[int(key[1:]) - 1] = value
    return "\n".join(lines) + "\n"


def parse(text: str):
    return parse_worklist(text, source="test.txt")


# --- the real input -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def big():
    return load_worklist(BIG_ORDER)


def test_big_order_matches_the_spec(big) -> None:
    """Every number PROJECT_INSTRUCTIONS.md, 'The Big Order', promises about the input."""
    assert len(big.robots) == 5
    assert big.num_skus == 100
    assert len(big.pallets) == 240
    assert len(big.orders) == 1000
    pallets_per_sku = Counter(len(p) for p in big.pallets_by_sku.values())
    assert pallets_per_sku == {1: 5, 2: 50, 3: 45}
    assert all(80 <= cap <= 300 for cap in big.sku_capacities)
    assert all(30 <= len(o.skus) <= 100 for o in big.orders)


def test_big_order_demand_versus_one_pallet(big) -> None:
    """The spec says each SKU's total demand 'comfortably exceeds what one pallet holds'.

    That's true for most SKUs but not all: 13 of 100 need less than one pallet's
    worth in total, so they never need replenishing. The skew is extreme at the top:
    SKU 0 needs ~37 pallets' worth. We pin the real numbers so a solver can rely on them.
    """
    ratios = {sku: big.total_demand[sku] / big.sku_capacities[sku] for sku in range(big.num_skus)}
    assert sum(r <= 1 for r in ratios.values()) == 13
    assert max(ratios, key=ratios.__getitem__) == 0 and ratios[0] > 36


def test_big_order_round_trips_through_dump(big) -> None:
    assert dump_worklist(big) == BIG_ORDER.read_text().rstrip("\n") + "\n"
    assert parse_worklist(dump_worklist(big)) == big


def test_ids_follow_file_order(big) -> None:
    assert [r.id for r in big.robots] == list(range(5))
    assert big.robots[0].position == Position(25, 22)  # first robot line of the file
    assert big.pallets[0].position == Position(10, 7) and big.pallets[0].sku == 33


# --- invalid fixtures: each fails with exactly the error its README row documents -----------

EXPECTED_FIXTURE_ERRORS = {
    "0.txt": (errors.NoRobots, 1),
    "1.txt": (errors.OutOfBounds, 2),
    "2.txt": (errors.UnknownSku, 8),
    "3.txt": (errors.Collision, 3),
    "4.txt": (errors.BlankLine, 3),
}


@pytest.mark.parametrize(("name", "expected"), sorted(EXPECTED_FIXTURE_ERRORS.items()))
def test_invalid_fixture_fails_for_its_documented_reason(name: str, expected) -> None:
    error_type, line = expected
    with pytest.raises(errors.WorklistError) as info:
        load_worklist(INVALID / name)
    assert type(info.value) is error_type, info.value.render()
    assert info.value.line == line


def test_every_invalid_fixture_has_an_expectation() -> None:
    """Adding a fixture without saying how it should fail is a test failure, not a silent pass."""
    assert {p.name for p in INVALID.glob("*.txt")} == set(EXPECTED_FIXTURE_ERRORS)


# --- syntax errors ---------------------------------------------------------------------------


def test_minimal_worklist_is_valid() -> None:
    wl = parse(minimal())
    assert wl.robots[0].position == Position(5, 5)
    assert wl.orders[0].demand == Counter({0: 1})


@pytest.mark.parametrize(
    ("text", "line", "col"),
    [
        ("", 1, 1),
        ("1\n5 5\n", 3, 1),  # stops before the SKU count
        ("\n".join(MINIMAL_LINES[:-1]) + "\n", 8, 1),  # promises 1 order, has none
    ],
)
def test_truncated_file(text: str, line: int, col: int) -> None:
    with pytest.raises(errors.UnexpectedEndOfFile) as info:
        parse(text)
    assert (info.value.line, info.value.col) == (line, col)


@pytest.mark.parametrize(
    ("replace", "line", "col"),
    [
        ({"L2": "5 five"}, 2, 3),
        ({"L2": "-1 5"}, 2, 1),  # signs aren't part of the format
        ({"L4": "10.5"}, 4, 1),
        ({"L8": "0 x"}, 8, 3),
        ({"L1": "# robots"}, 1, 1),  # the spec's '#' annotations aren't real syntax
    ],
)
def test_non_integer_token(replace: dict[str, str], line: int, col: int) -> None:
    with pytest.raises(errors.InvalidInteger) as info:
        parse(minimal(**replace))
    assert (info.value.line, info.value.col) == (line, col)


@pytest.mark.parametrize(
    ("replace", "line"),
    [
        ({"L2": "5"}, 2),  # robot missing y
        ({"L2": "5 5 5"}, 2),  # robot with an extra field
        ({"L6": "10 10"}, 6),  # pallet missing its SKU
        ({"L1": "1 2"}, 1),  # two counts on one line
    ],
)
def test_wrong_field_count(replace: dict[str, str], line: int) -> None:
    with pytest.raises(errors.WrongFieldCount) as info:
        parse(minimal(**replace))
    assert info.value.line == line


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (minimal(L2=""), 2),  # blank where a robot should be
        (minimal(L2="\n5 5"), 2),  # an extra blank line pushed between two records
        (minimal(L7="2", L8="   \n0"), 8),  # whitespace-only first order of two
    ],
)
def test_blank_line_inside_the_worklist(text: str, line: int) -> None:
    with pytest.raises(errors.BlankLine) as info:
        parse(text)
    assert info.value.line == line
    assert "deleted by accident" in info.value.note


def test_leading_blank_lines_are_skipped_but_numbering_stays_real() -> None:
    assert parse("\n  \n\t\n" + minimal()) == parse(minimal())
    with pytest.raises(errors.OutOfBounds) as info:
        parse("\n\n\n" + minimal(L2="60 5"))
    assert info.value.line == 5  # the robot's real line: 3 blanks + line 2


def test_source_map_records_real_lines() -> None:
    from_line = {"robot_count": 3, "robots": (4,), "capacities": (6,), "pallets": (8,), "orders": (10,)}
    src = _Source("\n\n" + minimal(), "test.txt")
    _, smap = _Reader(src).read()
    assert {k: getattr(smap, k) for k in from_line} == from_line


def test_blank_last_order_is_eof_not_wrong_field_count() -> None:
    """Trailing blank lines are stripped, so an empty final order reads as a missing order."""
    with pytest.raises(errors.UnexpectedEndOfFile):
        parse(minimal(L8=""))


def test_content_after_last_order() -> None:
    with pytest.raises(errors.UnexpectedContent) as info:
        parse(minimal() + "0\n")
    assert info.value.line == 9


# --- validation errors -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("replace", "error_type", "line", "col"),
    [
        ({"L4": "0"}, errors.NonPositiveCapacity, 4, 1),
        ({"L2": "60 5"}, errors.OutOfBounds, 2, 1),  # x == width: off by one
        ({"L2": "5 40"}, errors.OutOfBounds, 2, 3),  # y == height
        ({"L6": "10 40 0"}, errors.OutOfBounds, 6, 4),
        ({"L6": "10 0 0"}, errors.PalletInZone, 6, 4),  # fulfillment row
        ({"L6": "10 39 0"}, errors.PalletInZone, 6, 4),  # replenishment row
        ({"L6": "10 10 1"}, errors.UnknownSku, 6, 7),
        ({"L8": "0 0 7"}, errors.UnknownSku, 8, 5),
        ({"L2": "10 10"}, errors.Collision, 6, 1),  # robot and pallet share a cell
    ],
)
def test_validation_error(replace: dict[str, str], error_type, line: int, col: int) -> None:
    with pytest.raises(error_type) as info:
        parse(minimal(**replace))
    assert (info.value.line, info.value.col) == (line, col), info.value.render()


def test_pallet_pallet_collision_points_at_second_pallet() -> None:
    text = "1\n5 5\n1\n10\n2\n10 10 0\n10 10 0\n1\n0\n"
    with pytest.raises(errors.Collision) as info:
        parse(text)
    assert info.value.line == 7
    assert "line 6" in info.value.note


def test_order_for_sku_without_pallet() -> None:
    text = "1\n5 5\n2\n10\n10\n1\n10 10 0\n1\n0 1\n"  # SKU 1 is defined but never stocked
    with pytest.raises(errors.NoPalletForSku) as info:
        parse(text)
    assert (info.value.line, info.value.col) == (9, 3)


@pytest.mark.parametrize("replace", [{"L2": "0 0"}, {"L2": "59 39"}, {"L6": "0 1 0"}, {"L6": "59 38 0"}])
def test_grid_edges_are_valid(replace: dict[str, str]) -> None:
    """Robots may start anywhere on the grid, including the zone rows; pallets anywhere off them."""
    parse(minimal(**replace))


def test_custom_grid() -> None:
    with pytest.raises(errors.OutOfBounds):
        parse_worklist(minimal(), grid=Grid(width=5, height=5))


def test_zero_orders_and_zero_pallets_are_valid() -> None:
    """Degenerate but well-formed: there's simply nothing to do."""
    wl = parse("1\n5 5\n0\n0\n0\n")
    assert (wl.num_skus, wl.pallets, wl.orders) == (0, (), ())


# --- leniency ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant",
    [
        minimal().rstrip("\n"),  # no final newline (like BIG_ORDER.txt)
        minimal() + "\n\n  \n",  # trailing blank lines
        minimal().replace("\n", "\r\n"),  # CRLF
        minimal().replace("10 10 0", "  10\t10   0  "),  # extra whitespace and tabs
    ],
)
def test_harmless_formatting_variations(variant: str) -> None:
    assert parse(variant) == parse(minimal())


def test_leading_zeros_are_plain_integers() -> None:
    assert parse(minimal(L2="05 005")).robots[0].position == Position(5, 5)


# --- diagnostics ------------------------------------------------------------------------------


def test_error_rendering() -> None:
    with pytest.raises(errors.WorklistError) as info:
        load_worklist(INVALID / "1.txt")
    assert info.value.render() == (
        f"{INVALID / '1.txt'}:2:1: error[out-of-bounds]: robot 0 starts at (1000, 1000), "
        "outside the 60x40 grid\n"
        "  |\n"
        "2 | 1000 1000\n"
        "  | ^^^^ x must be in 0..59"
    )


def test_eof_error_renders_without_a_snippet() -> None:
    with pytest.raises(errors.UnexpectedEndOfFile) as info:
        parse("1\n")
    rendered = info.value.render()
    assert rendered.startswith("test.txt:2:1: error[unexpected-eof]: expected robot 0's starting position")
    assert "note: the worklist ends after line 1" in rendered


def test_errors_are_grouped_by_phase() -> None:
    assert issubclass(errors.InvalidInteger, errors.WorklistSyntaxError)
    assert issubclass(errors.Collision, errors.WorklistValidationError)
    assert issubclass(errors.WorklistSyntaxError, errors.WorklistError)


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_ok(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", str(BIG_ORDER)]) == 0
    out = capsys.readouterr().out
    assert "OK" in out and "orders:  1000" in out


def test_cli_reports_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", str(INVALID / "3.txt")]) == 1
    assert "error[collision]" in capsys.readouterr().err


# --- immutability: frozen is shallow, so cached values must be read-only too -----------------


def test_cached_mappings_are_read_only(big) -> None:
    """Regression: these used to be plain dict/Counter objects that any caller could mutate."""
    with pytest.raises(TypeError):
        big.pallets_by_sku[0] = ()  # type: ignore[index]
    with pytest.raises(TypeError):
        big.total_demand[0] = 0  # type: ignore[index]
    with pytest.raises(TypeError):
        big.orders[0].demand[0] = 0  # type: ignore[index]


def test_read_only_mappings_still_compare_and_convert(big) -> None:
    order = parse(minimal(L8="0 0")).orders[0]
    assert order.demand == {0: 2}
    assert Counter(big.total_demand).most_common(1)[0][0] == 0


def test_str_of_an_error_is_its_rendering() -> None:
    with pytest.raises(errors.WorklistError) as info:
        parse(minimal(L2="60 5"))
    assert str(info.value) == info.value.render()


def test_pallet_sku_when_no_skus_are_defined() -> None:
    with pytest.raises(errors.UnknownSku) as info:
        parse("1\n5 5\n0\n1\n10 10 0\n0\n")
    assert "no SKUs are defined" in info.value.message


def test_summary_of_a_worklist_without_orders() -> None:
    summary = summarize(parse("1\n5 5\n0\n0\n0\n"))
    assert "orders:  0" in summary and "busiest" not in summary


def test_cli_requires_a_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main([])
    assert info.value.code == 2
