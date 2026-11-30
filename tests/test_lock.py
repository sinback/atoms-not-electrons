"""The SessionStart lock makes protected files read-only and can be undone by a human."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from guardrails.lock import lock, unlock
from guardrails.manifest import MANIFEST_RELPATH


def is_write_protected(path: Path) -> bool:
    return not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)


def test_lock_then_unlock_round_trip(fake_repo: Path) -> None:
    targets = [
        fake_repo / "PROJECT_INSTRUCTIONS.md",
        fake_repo / "worklists/BIG_ORDER.txt",
        fake_repo / MANIFEST_RELPATH,
    ]
    try:
        report = lock(fake_repo)
        assert all("locked" in line for line in report), report
        assert all(is_write_protected(p) for p in targets)
    finally:
        unlock(fake_repo)  # also clears chattr +i so pytest can delete tmp_path
    assert not any(is_write_protected(p) for p in targets)
    (fake_repo / "worklists/BIG_ORDER.txt").write_text("writable again\n")


def test_locked_file_rejects_writes_even_for_root(fake_repo: Path) -> None:
    """As root, only chattr's immutable flag stops a write; plain chmod doesn't."""
    target = fake_repo / "worklists/BIG_ORDER.txt"
    try:
        report = lock(fake_repo)
        immutable = any("chattr" in line for line in report if "BIG_ORDER" in line)
        if os.geteuid() == 0 and not immutable:
            return  # chattr unavailable here; the hook and PR check remain the guard
        try:
            target.write_text("tampered\n")
        except PermissionError:
            return
        raise AssertionError("locked protected file was writable")
    finally:
        unlock(fake_repo)


def test_lock_reports_missing_files_without_crashing(fake_repo: Path) -> None:
    (fake_repo / "PROJECT_INSTRUCTIONS.md").unlink()
    try:
        assert any("missing" in line for line in lock(fake_repo))
    finally:
        unlock(fake_repo)


def test_lock_is_idempotent(fake_repo: Path) -> None:
    """Regression: on session resume the files are already immutable, and the
    immutable flag blocks chmod too, so a second lock used to report failures."""
    try:
        lock(fake_repo)
        second = lock(fake_repo)
        assert not any("failed" in line for line in second), second
        assert all("locked" in line for line in second), second
    finally:
        unlock(fake_repo)
