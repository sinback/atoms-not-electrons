"""Every vulture_allowlist.py entry must still be needed.

vulture has no built-in check for stale allowlist entries. So we run it on the same
paths and confidence as CI, but *without* the allowlist, and require every allowlisted
name to still be flagged. When code starts using an allowlisted name for real (say, the
milestone 5 solver calling World.copy), this test fails and says which entry to delete.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ALLOWLIST = REPO / "vulture_allowlist.py"
FLAGGED = re.compile(r"unused \w+ '(\w+)'")


def allowlisted_names() -> set[str]:
    """The names the allowlist vouches for: `name` or the last part of `Owner.name` / `_.name`."""
    names = set()
    for node in ast.parse(ALLOWLIST.read_text()).body:
        if isinstance(node, ast.Expr):
            value = node.value
            if isinstance(value, ast.Attribute):
                names.add(value.attr)
            elif isinstance(value, ast.Name):
                names.add(value.id)
    return names


def flagged_without_allowlist() -> set[str]:
    config = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["vulture"]
    paths = [p for p in config["paths"] if p != ALLOWLIST.name]
    result = subprocess.run(
        [sys.executable, "-m", "vulture", *paths, "--min-confidence", str(config["min_confidence"])],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    return set(FLAGGED.findall(result.stdout))


def test_allowlist_has_entries_to_check() -> None:
    assert len(allowlisted_names()) >= 5


def test_every_allowlist_entry_is_still_needed() -> None:
    pytest.importorskip("vulture")
    stale = allowlisted_names() - flagged_without_allowlist()
    assert not stale, f"vulture no longer flags {sorted(stale)}: delete them from vulture_allowlist.py"
