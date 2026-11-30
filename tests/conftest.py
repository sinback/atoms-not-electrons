from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from guardrails.manifest import MANIFEST_RELPATH

FAKE_FILES = {
    "PROJECT_INSTRUCTIONS.md": "# instructions\n",
    "worklists/BIG_ORDER.txt": "1\n5 5\n",
}


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    """A throwaway repo layout with its own manifest, so tests never touch the real files."""
    lines = ["# test manifest"]
    for rel, text in FAKE_FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        lines.append(f"{hashlib.sha256(text.encode()).hexdigest()}  {rel}")
    manifest = tmp_path / MANIFEST_RELPATH
    manifest.parent.mkdir(parents=True)
    manifest.write_text("\n".join(lines) + "\n")
    (tmp_path / "src").mkdir()
    return tmp_path
