"""Claude Code SessionStart hook: make protected files read-only at the OS level.

Tries `chattr +i` first. The immutable flag stops even root, and cloud
sessions run as root, where plain permission bits are ignored. If chattr
isn't available or permitted (macOS, or a non-root Linux user), it falls back
to `chmod a-w`, which does stop a non-root user's tools.

This is a speed bump, not a brick wall: root can `chattr -i`. The PreToolUse hook
refuses that command, and the PR check backs everything up on GitHub.

The lock is taken with the content checked out at that moment. When a git
sync (checkout, merge, ...) needs to change a protected file mid-session,
guardrails/sync.py lifts `chattr +i` on just those files for that one command
and relocks with this module afterwards (see .claude/README.md).

Idempotent: on session resume the files are usually still immutable from the
last run, and the immutable flag blocks chmod too, so those are reported as
already locked rather than retried.

Humans who really need to change a protected file run:
    python3 guardrails/lock.py --unlock
Never fails the session: always exits 0. Its stdout is added to Claude's context.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guardrails.manifest import REPO_ROOT, protected_relpaths


def _run(*argv: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _chattr(flag: str, path: Path) -> bool:
    result = _run("chattr", flag, str(path))
    return result is not None and result.returncode == 0


def _is_immutable(path: Path) -> bool:
    result = _run("lsattr", "-d", str(path))
    if result is None or result.returncode != 0 or not result.stdout.strip():
        return False
    return "i" in result.stdout.split()[0]  # first field is the flag string, e.g. ----i---------e----


def _set_writable(path: Path, writable: bool) -> None:
    mode = path.stat().st_mode
    write_bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    os.chmod(path, (mode | stat.S_IWUSR) if writable else (mode & ~write_bits))


def lock(root: Path = REPO_ROOT, relpaths: list[str] | None = None) -> list[str]:
    """Lock `relpaths` (default: every protected file in root's current manifest)."""
    report = []
    for rel in protected_relpaths(root) if relpaths is None else relpaths:
        path = root / rel
        if not path.is_file():
            report.append(f"{rel}: missing (nothing to lock)")
            continue
        if _is_immutable(path):
            report.append(f"{rel}: already locked (chattr +i)")
            continue
        try:
            _set_writable(path, False)
        except OSError as exc:
            report.append(f"{rel}: chmod failed ({exc})")
            continue
        method = "chattr +i and chmod a-w" if _chattr("+i", path) else "chmod a-w only"
        report.append(f"{rel}: locked ({method})")
    return report


def unlock(root: Path = REPO_ROOT, relpaths: list[str] | None = None) -> list[str]:
    """Fully unlock `relpaths` (default: every protected file): clear +i and restore write bits."""
    report = []
    for rel in protected_relpaths(root) if relpaths is None else relpaths:
        path = root / rel
        if path.is_file():
            _chattr("-i", path)
            _set_writable(path, True)
            report.append(f"{rel}: unlocked")
    return report


def lift_immutable(root: Path, relpaths: list[str]) -> None:
    """Clear only `chattr +i`, keeping `chmod a-w`, so git (as root) can replace these files.

    git replaces a file by unlinking it and writing a new one, and unlinking is governed by
    the directory's permissions, so the remaining `chmod a-w` doesn't stop git (or root).
    """
    for rel in relpaths:
        if (root / rel).is_file():
            _chattr("-i", root / rel)


def main(argv: list[str]) -> int:
    try:
        if "--unlock" in argv:
            print("\n".join(unlock()))
        else:
            lines = lock()
            print(
                "Guardrails: protected files are locked read-only for this session. "
                "Do not modify them; ask the user if you think one needs to change."
            )
            print("\n".join(f"  - {line}" for line in lines))
    except Exception as exc:
        print(f"Guardrails: could not lock protected files ({exc!r}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
