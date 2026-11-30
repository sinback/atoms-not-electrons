"""The PR check flags protected content and guardrail changes, including renames."""

from __future__ import annotations

from guardrails.pr_check import classify, is_guardrail_path

PROTECTED = ["PROJECT_INSTRUCTIONS.md", "worklists/BIG_ORDER.txt", ".github/protected-files.sha256"]


def f(filename: str, status: str = "modified", previous: str | None = None) -> dict:
    item = {"filename": filename, "status": status}
    if previous:
        item["previous_filename"] = previous
    return item


def test_ordinary_pr_passes() -> None:
    assert classify([f("src/parser.py", "added"), f("README.md")], PROTECTED) == ([], [])


def test_modifying_protected_file_fails() -> None:
    content, guard = classify([f("worklists/BIG_ORDER.txt")], PROTECTED)
    assert len(content) == 1 and guard == []


def test_deleting_protected_file_fails() -> None:
    content, _ = classify([f("PROJECT_INSTRUCTIONS.md", "removed")], PROTECTED)
    assert content


def test_renaming_protected_file_away_fails() -> None:
    content, _ = classify([f("worklists/OLD.txt", "renamed", previous="worklists/BIG_ORDER.txt")], PROTECTED)
    assert content


def test_editing_the_manifest_counts_as_protected_content() -> None:
    content, _ = classify([f(".github/protected-files.sha256")], PROTECTED)
    assert content


def test_guardrail_changes_are_flagged_separately() -> None:
    content, guard = classify(
        [
            f("guardrails/pretooluse.py"),
            f(".claude/settings.json"),
            f(".github/workflows/protected-files.yml"),
        ],
        PROTECTED,
    )
    assert content == [] and len(guard) == 3


def test_ordinary_ci_and_fixture_changes_are_not_guardrails() -> None:
    assert not is_guardrail_path(".github/workflows/ci.yml")
    assert not is_guardrail_path("worklists/invalid/4.txt")
    assert not is_guardrail_path("guardrails_notes.md")
