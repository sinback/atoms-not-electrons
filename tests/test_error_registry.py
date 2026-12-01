"""No dead error types: every concrete LocatedError is raised in src/ and asserted in a test.

Coverage can't catch an unused exception class: its body runs at import time,
so it always looks 'covered'. vulture can't either, because a class that's
referenced (say, only by its own test) isn't 'unused'. So we check the two
things that matter directly, by reading the code's AST:

1. the parser can raise it: some module in src/warehouse refers to it as
   `errors.<Name>`, the way the parser hands error classes to `_Source.error`
   (or a direct `raise errors.<Name>(...)`), and
2. some test asserts it: a test module refers to it as `errors.<Name>`.

Abstract base classes (ones with subclasses) are exempt: they exist for
`except` clauses and isinstance checks, not to be raised.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from warehouse import errors
from warehouse.sim.rules import Rule

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src/warehouse"
TESTS = REPO / "tests"


def _all_error_classes() -> list[type[errors.LocatedError]]:
    found, stack = [], [errors.LocatedError]
    while stack:
        cls = stack.pop()
        found.append(cls)
        stack.extend(cls.__subclasses__())
    return found


CONCRETE = sorted((c for c in _all_error_classes() if not c.__subclasses__()), key=lambda c: c.__name__)


def _errors_attribute_refs(paths: list[Path]) -> set[str]:
    """Names X appearing as `errors.X` anywhere in these files."""
    refs: set[str] = set()
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "errors"
            ):
                refs.add(node.attr)
    return refs


RAISED_IN_SRC = _errors_attribute_refs([p for p in SRC.rglob("*.py") if p.name != "errors.py"])
ASSERTED_IN_TESTS = _errors_attribute_refs(
    [p for p in TESTS.glob("test_*.py") if p.name != Path(__file__).name]
)


def test_there_are_concrete_errors_to_check() -> None:
    """Guard against the registry itself going vacuous (e.g. a refactor that renames the module)."""
    assert len(CONCRETE) >= 10


@pytest.mark.parametrize("cls", CONCRETE, ids=lambda c: c.__name__)
def test_error_is_raised_somewhere(cls: type[errors.LocatedError]) -> None:
    assert cls.__name__ in RAISED_IN_SRC, (
        f"{cls.__name__} is never raised in src/warehouse: delete it or use it"
    )


@pytest.mark.parametrize("cls", CONCRETE, ids=lambda c: c.__name__)
def test_error_is_asserted_by_a_test(cls: type[errors.LocatedError]) -> None:
    assert cls.__name__ in ASSERTED_IN_TESTS, (
        f"no test asserts {cls.__name__}: add one to tests/test_parser.py"
    )


@pytest.mark.parametrize("cls", CONCRETE, ids=lambda c: c.__name__)
def test_error_codes_are_unique_and_kebab_case(cls: type[errors.LocatedError]) -> None:
    codes = [c.code for c in CONCRETE]
    assert codes.count(cls.code) == 1, f"duplicate code {cls.code!r}"
    assert cls.code == cls.code.lower() and " " not in cls.code and "_" not in cls.code


# --- simulator rules: the same "no dead types" rule, for the Rule enum ----------------------


def _attribute_refs(paths: list[Path], owner: str) -> set[str]:
    """Names X appearing as `<owner>.X` in these files."""
    refs: set[str] = set()
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == owner
            ):
                refs.add(node.attr)
    return refs


RULES = list(Rule)
RULES_PRODUCED_IN_SRC = _attribute_refs(list(SRC.rglob("*.py")), "Rule")
RULES_ASSERTED_IN_TESTS = _attribute_refs(
    [p for p in TESTS.glob("test_*.py") if p.name != Path(__file__).name], "Rule"
)


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.name)
def test_rule_is_produced_somewhere(rule: Rule) -> None:
    assert rule.name in RULES_PRODUCED_IN_SRC, (
        f"Rule.{rule.name} is never produced in src/: delete it or use it"
    )


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.name)
def test_rule_is_asserted_by_a_test(rule: Rule) -> None:
    assert rule.name in RULES_ASSERTED_IN_TESTS, f"no test asserts Rule.{rule.name}"


def test_rule_codes_are_unique() -> None:
    codes = [r.code for r in RULES]
    assert len(codes) == len(set(codes))
