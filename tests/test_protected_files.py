"""The real repo's protected files must match their pinned checksums."""

from __future__ import annotations

from pathlib import Path

import pytest

from guardrails.manifest import MANIFEST_RELPATH, find_mismatches, load_manifest, protected_relpaths


def test_protected_files_match_pinned_checksums() -> None:
    assert find_mismatches() == [], (
        "A protected file changed. These files must never be modified; revert the change."
    )


def test_manifest_pins_the_files_milestone_0_protects() -> None:
    pinned = {entry.relpath for entry in load_manifest()}
    assert {"PROJECT_INSTRUCTIONS.md", "worklists/BIG_ORDER.txt"} <= pinned


def test_manifest_pins_the_vendored_testbench_original() -> None:
    """The referee's verbatim code gets the same protection as the problem statement.

    Only a human adds entries to the manifest (agents can't edit it), so until that
    happens this test fails on purpose.
    """
    pinned = {entry.relpath for entry in load_manifest()}
    assert "vendor/ti-testbench/original.mjs" in pinned, (
        "vendor/ti-testbench/original.mjs isn't pinned in .github/protected-files.sha256 yet"
    )


def test_manifest_protects_itself() -> None:
    assert MANIFEST_RELPATH in protected_relpaths()


def test_detects_modified_file(fake_repo: Path) -> None:
    (fake_repo / "worklists/BIG_ORDER.txt").write_text("tampered\n")
    [problem] = find_mismatches(fake_repo)
    assert problem.startswith("worklists/BIG_ORDER.txt: expected")


def test_detects_missing_file(fake_repo: Path) -> None:
    (fake_repo / "PROJECT_INSTRUCTIONS.md").unlink()
    assert find_mismatches(fake_repo) == ["PROJECT_INSTRUCTIONS.md: missing"]


@pytest.mark.parametrize("bad_line", ["not-a-hash  file.txt", "a" * 64 + " single-space.txt"])
def test_malformed_manifest_line_is_an_error(fake_repo: Path, bad_line: str) -> None:
    (fake_repo / MANIFEST_RELPATH).write_text(bad_line + "\n")
    with pytest.raises(ValueError, match="malformed"):
        load_manifest(fake_repo)


def test_empty_manifest_is_an_error(fake_repo: Path) -> None:
    (fake_repo / MANIFEST_RELPATH).write_text("# nothing here\n")
    with pytest.raises(ValueError, match="no protected files"):
        load_manifest(fake_repo)
