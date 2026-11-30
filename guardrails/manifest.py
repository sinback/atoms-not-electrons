"""Parse and verify .github/protected-files.sha256, the single source of truth."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_RELPATH = ".github/protected-files.sha256"


@dataclass(frozen=True)
class ProtectedFile:
    relpath: str  # POSIX path relative to the repo root
    sha256: str


def load_manifest(root: Path = REPO_ROOT) -> list[ProtectedFile]:
    """Return the pinned files. Blank lines and '#' comments are ignored."""
    entries: list[ProtectedFile] = []
    text = (root / MANIFEST_RELPATH).read_text(encoding="utf-8")
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        digest, sep, relpath = line.partition("  ")  # sha256sum uses two spaces
        if not sep or len(digest) != 64 or not relpath:
            raise ValueError(f"{MANIFEST_RELPATH}:{lineno}: malformed line: {raw!r}")
        entries.append(ProtectedFile(relpath=relpath.strip(), sha256=digest.lower()))
    if not entries:
        raise ValueError(f"{MANIFEST_RELPATH}: no protected files listed")
    return entries


def protected_relpaths(root: Path = REPO_ROOT) -> list[str]:
    """Every path agents must not modify: the pinned files plus the manifest itself."""
    return [entry.relpath for entry in load_manifest(root)] + [MANIFEST_RELPATH]


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def find_mismatches(root: Path = REPO_ROOT) -> list[str]:
    """Human-readable problems; an empty list means every pinned file is intact."""
    problems: list[str] = []
    for entry in load_manifest(root):
        path = root / entry.relpath
        if not path.is_file():
            problems.append(f"{entry.relpath}: missing")
        elif (actual := sha256_of(path)) != entry.sha256:
            problems.append(f"{entry.relpath}: expected {entry.sha256}, found {actual}")
    return problems
