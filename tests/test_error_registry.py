"""No dead error types: every concrete WorklistError is raised in src/ and asserted in a test.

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

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src/warehouse"
TESTS = REPO / "tests"


def _all_error_classes() -> list[type[errors.WorklistError]]:
    found, stack = [], [errors.WorklistError]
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


RAISED_IN_SRC = _errors_attribute_refs([p for p in SRC.glob("*.py") if p.name != "errors.py"])
ASSERTED_IN_TESTS = _errors_attribute_refs(
    [p for p in TESTS.glob("test_*.py") if p.name != Path(__file__).name]
)


def test_there_are_concrete_errors_to_check() -> None:
    """Guard against the registry itself going vacuous (e.g. a refactor that renames the module)."""
    assert len(CONCRETE) >= 10


@pytest.mark.parametrize("cls", CONCRETE, ids=lambda c: c.__name__)
def test_error_is_raised_somewhere(cls: type[errors.WorklistError]) -> None:
    assert cls.__name__ in RAISED_IN_SRC, (
        f"{cls.__name__} is never raised in src/warehouse: delete it or use it"
    )


@pytest.mark.parametrize("cls", CONCRETE, ids=lambda c: c.__name__)
def test_error_is_asserted_by_a_test(cls: type[errors.WorklistError]) -> None:
    assert cls.__name__ in ASSERTED_IN_TESTS, (
        f"no test asserts {cls.__name__}: add one to tests/test_parser.py"
    )


@pytest.mark.parametrize("cls", CONCRETE, ids=lambda c: c.__name__)
def test_error_codes_are_unique_and_kebab_case(cls: type[errors.WorklistError]) -> None:
    codes = [c.code for c in CONCRETE]
    assert codes.count(cls.code) == 1, f"duplicate code {cls.code!r}"
    assert cls.code == cls.code.lower() and " " not in cls.code and "_" not in cls.code
