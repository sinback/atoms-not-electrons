"""The PR check flags protected content and guardrail changes, including renames."""

from __future__ import annotations

import io
import json

import pytest

from guardrails import pr_check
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


# --- main() and the GitHub API call, with the network faked -------------------------------


@pytest.fixture
def pr_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("PR_NUMBER", "7")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")


def fake_files(monkeypatch: pytest.MonkeyPatch, files: list[dict]) -> None:
    monkeypatch.setattr(pr_check, "fetch_changed_files", lambda repo, pr, token: files)


def test_main_passes_an_ordinary_pr(pr_env, monkeypatch, capsys) -> None:
    fake_files(monkeypatch, [f("src/warehouse/parser.py")])
    assert pr_check.main() == 0
    assert "OK: none of the 1 changed files" in capsys.readouterr().out


def test_main_fails_on_protected_content(pr_env, monkeypatch, capsys) -> None:
    fake_files(monkeypatch, [f("worklists/BIG_ORDER.txt")])
    assert pr_check.main() == 1
    assert "::error title=Protected file modified::" in capsys.readouterr().out


def test_main_fails_on_guardrail_changes(pr_env, monkeypatch, capsys) -> None:
    fake_files(monkeypatch, [f("guardrails/lock.py")])
    assert pr_check.main() == 1
    assert "needs maintainer override" in capsys.readouterr().out


def test_main_fails_closed_when_github_truncates_the_file_list(pr_env, monkeypatch, capsys) -> None:
    fake_files(monkeypatch, [f(f"src/f{i}.py") for i in range(pr_check.GITHUB_FILE_LIST_CAP)])
    assert pr_check.main() == 1
    assert "can't list them all" in capsys.readouterr().out


def test_fetch_pages_until_empty(monkeypatch) -> None:
    pages = {1: [f("a.py"), f("b.py")], 2: [f("c.py")], 3: []}
    seen = []

    def fake_urlopen(req, timeout):
        page = int(req.full_url.rsplit("page=", 1)[1])
        seen.append((page, req.get_header("Authorization")))
        return io.BytesIO(json.dumps(pages[page]).encode())

    monkeypatch.setattr(pr_check.urllib.request, "urlopen", fake_urlopen)
    files = pr_check.fetch_changed_files("owner/repo", "7", "tok")
    assert [x["filename"] for x in files] == ["a.py", "b.py", "c.py"]
    assert seen == [(1, "Bearer tok"), (2, "Bearer tok"), (3, "Bearer tok")]
