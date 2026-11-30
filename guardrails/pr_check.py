"""PR status check: fail any pull request that touches protected files or the guardrails.

Runs from .github/workflows/protected-files.yml on `pull_request_target`, so
the copy of this script that runs (and the manifest it reads) always comes
from the *base* branch. A PR can't weaken the check by editing it. The PR's
code is never checked out or executed; we only ask the GitHub API which
paths the PR changes.

Two kinds of path fail the check:
  - Protected content (the manifest): must never change.
  - Guardrail machinery (GUARDRAIL_PATHS): may change, but only with a
    maintainer's deliberate override (ruleset bypass), never by accident.

Usage (CI): GITHUB_REPOSITORY=owner/repo PR_NUMBER=7 GITHUB_TOKEN=... python3 guardrails/pr_check.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guardrails.manifest import REPO_ROOT, protected_relpaths

# Changing any of these could switch a guardrail off, so a human must approve it explicitly.
GUARDRAIL_PATHS = (
    "guardrails/",
    ".claude/settings.json",
    ".github/workflows/protected-files.yml",
    ".github/CODEOWNERS",
)
# GitHub's "list PR files" endpoint returns at most this many; past it we can't see everything.
GITHUB_FILE_LIST_CAP = 3000


def is_guardrail_path(path: str) -> bool:
    return any(path == g or (g.endswith("/") and path.startswith(g)) for g in GUARDRAIL_PATHS)


def classify(changed: list[dict], protected: list[str]) -> tuple[list[str], list[str]]:
    """Split a PR's changed files into (protected-content hits, guardrail hits).

    `changed` items are GitHub API PR-file objects; renames carry
    `previous_filename`, and moving a protected file away counts as touching it.
    """
    protected_set = set(protected)
    content_hits, guardrail_hits = [], []
    for item in changed:
        names = {item["filename"], item.get("previous_filename") or item["filename"]}
        label = " <- ".join(sorted(names, reverse=True)) + f" ({item.get('status', 'changed')})"
        if names & protected_set:
            content_hits.append(label)
        elif any(is_guardrail_path(n) for n in names):
            guardrail_hits.append(label)
    return content_hits, guardrail_hits


def fetch_changed_files(repo: str, pr_number: str, token: str) -> list[dict]:
    files: list[dict] = []
    page = 1
    while True:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/pulls/{pr_number}/files?per_page=100&page={page}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            batch = json.load(resp)
        if not batch:
            return files
        files.extend(batch)
        page += 1


def main() -> int:
    repo, pr_number = os.environ["GITHUB_REPOSITORY"], os.environ["PR_NUMBER"]
    changed = fetch_changed_files(repo, pr_number, os.environ["GITHUB_TOKEN"])
    if len(changed) >= GITHUB_FILE_LIST_CAP:
        print(
            f"::error::PR changes {len(changed)}+ files; GitHub can't list them all, so "
            "protected files can't be verified. Split the PR."
        )
        return 1

    content_hits, guardrail_hits = classify(changed, protected_relpaths(REPO_ROOT))
    for hit in content_hits:
        print(f"::error title=Protected file modified::{hit}")
    for hit in guardrail_hits:
        print(f"::error title=Guardrail changed (needs maintainer override)::{hit}")
    if content_hits:
        print(
            "This PR modifies files pinned in .github/protected-files.sha256. They must never "
            "change; revert those changes."
        )
    if guardrail_hits:
        print(
            "This PR changes guardrail machinery. If that's intentional, a maintainer can "
            "merge it with a ruleset bypass after reviewing the change."
        )
    if not (content_hits or guardrail_hits):
        print(f"OK: none of the {len(changed)} changed files are protected.")
    return 1 if (content_hits or guardrail_hits) else 0


if __name__ == "__main__":
    sys.exit(main())
