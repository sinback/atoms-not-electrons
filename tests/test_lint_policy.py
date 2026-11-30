"""Lint suppressions that hide misplaced imports must say why (see CLAUDE.md, 'Imports go at the top').

Ruff enforces E402 (import not at top of module) and PLC0415 (import inside a
function). A `# noqa` for either is allowed only with a same-line justification:

    import heavy_thing  # noqa: PLC0415  # justification: only the rare --profile path needs it
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}
GUARDED_RULES = ("E402", "PLC0415")
NOQA = re.compile(r"#\s*noqa:([^#\n]*)(#.*)?$")


def python_files() -> list[Path]:
    return [p for p in REPO.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(REPO).parts)]


def unjustified_suppressions(text: str) -> list[tuple[int, str]]:
    found = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        m = NOQA.search(line)
        if not m:
            continue
        codes = {c.strip() for c in m.group(1).split(",")}
        trailing = m.group(2) or ""
        if codes & set(GUARDED_RULES) and "justification:" not in trailing:
            found.append((lineno, line.strip()))
    return found


def test_no_unjustified_import_suppressions() -> None:
    offenders = [
        f"{path.relative_to(REPO)}:{lineno}: {line}"
        for path in python_files()
        for lineno, line in unjustified_suppressions(path.read_text())
    ]
    assert offenders == [], "move these imports to the top, or justify the noqa:\n" + "\n".join(offenders)


def test_policy_check_recognizes_both_forms() -> None:
    assert unjustified_suppressions("import os  # noqa: E402\n") == [(1, "import os  # noqa: E402")]
    assert unjustified_suppressions("import os  # noqa: F401, PLC0415\n")
    assert not unjustified_suppressions("import os  # noqa: E402  # justification: optional dependency\n")
    assert not unjustified_suppressions("import os  # noqa: F401\n")  # other rules are ruff's business
