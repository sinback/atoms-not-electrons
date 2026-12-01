"""The PreToolUse hook blocks writes to protected files and allows everything else."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from guardrails import pretooluse
from guardrails.pretooluse import evaluate

REPO_ROOT = Path(__file__).resolve().parents[1]


def bash(command: str, cwd: Path) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}


# --- file tools ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit"])
@pytest.mark.parametrize(
    "path", ["worklists/BIG_ORDER.txt", "./worklists/../worklists/BIG_ORDER.txt", "PROJECT_INSTRUCTIONS.md"]
)
def test_file_tools_blocked_on_protected_paths(fake_repo: Path, tool: str, path: str) -> None:
    event = {"tool_name": tool, "tool_input": {"file_path": path}, "cwd": str(fake_repo)}
    assert evaluate(event, fake_repo) is not None


def test_absolute_path_is_blocked(fake_repo: Path) -> None:
    abspath = str(fake_repo / "worklists/BIG_ORDER.txt")
    event = {"tool_name": "Write", "tool_input": {"file_path": abspath}, "cwd": "/"}
    assert evaluate(event, fake_repo) is not None


def test_manifest_itself_is_blocked(fake_repo: Path) -> None:
    event = {
        "tool_name": "Edit",
        "tool_input": {"file_path": ".github/protected-files.sha256"},
        "cwd": str(fake_repo),
    }
    assert evaluate(event, fake_repo) is not None


def test_symlink_to_protected_file_is_blocked(fake_repo: Path) -> None:
    (fake_repo / "src/sneaky.txt").symlink_to(fake_repo / "worklists/BIG_ORDER.txt")
    event = {"tool_name": "Write", "tool_input": {"file_path": "src/sneaky.txt"}, "cwd": str(fake_repo)}
    assert evaluate(event, fake_repo) is not None


def test_notebook_edit_uses_notebook_path(fake_repo: Path) -> None:
    event = {
        "tool_name": "NotebookEdit",
        "tool_input": {"notebook_path": "PROJECT_INSTRUCTIONS.md"},
        "cwd": str(fake_repo),
    }
    assert evaluate(event, fake_repo) is not None


@pytest.mark.parametrize("path", ["src/parser.py", "worklists/invalid/0.txt", "README.md"])
def test_file_tools_allowed_elsewhere(fake_repo: Path, path: str) -> None:
    event = {"tool_name": "Write", "tool_input": {"file_path": path}, "cwd": str(fake_repo)}
    assert evaluate(event, fake_repo) is None


def test_reads_are_never_blocked(fake_repo: Path) -> None:
    event = {
        "tool_name": "Read",
        "tool_input": {"file_path": "worklists/BIG_ORDER.txt"},
        "cwd": str(fake_repo),
    }
    assert evaluate(event, fake_repo) is None


# --- Bash ------------------------------------------------------------------------------------

BLOCKED_COMMANDS = [
    "echo hi > worklists/BIG_ORDER.txt",
    "echo hi >> PROJECT_INSTRUCTIONS.md",
    "echo hi >| worklists/BIG_ORDER.txt",
    "printf x 2> worklists/BIG_ORDER.txt",
    "cat > worklists/BIG_ORDER.txt <<EOF",
    "echo hi | tee -a worklists/BIG_ORDER.txt",
    "sed -i 's/1000/999/' worklists/BIG_ORDER.txt",
    "sed --in-place=.bak 's/a/b/' PROJECT_INSTRUCTIONS.md",
    "perl -pi -e 's/a/b/' PROJECT_INSTRUCTIONS.md",
    "rm worklists/BIG_ORDER.txt",
    "rm -rf worklists",
    "rm -rf .",
    "rm worklists/*.txt",
    "mv PROJECT_INSTRUCTIONS.md /tmp/",
    "chmod u+w worklists/BIG_ORDER.txt",
    "chattr -i worklists/BIG_ORDER.txt",
    "truncate -s 0 PROJECT_INSTRUCTIONS.md",
    "cp /tmp/other.txt worklists/BIG_ORDER.txt",
    "cp /tmp/BIG_ORDER.txt worklists/",
    "dd if=/dev/zero of=worklists/BIG_ORDER.txt",
    "git checkout -- worklists/BIG_ORDER.txt",
    "git restore PROJECT_INSTRUCTIONS.md",
    "git rm PROJECT_INSTRUCTIONS.md",
    "find . -name BIG_ORDER.txt -delete",
    "cd worklists && rm BIG_ORDER.txt",
    "ls; sudo rm worklists/BIG_ORDER.txt",
    "FOO=1 env rm PROJECT_INSTRUCTIONS.md",
    "bash -c 'echo x > worklists/BIG_ORDER.txt'",
    'sh -c "rm PROJECT_INSTRUCTIONS.md"',
    "eval 'rm PROJECT_INSTRUCTIONS.md'",
    "echo ok\nrm PROJECT_INSTRUCTIONS.md",
    "python3 guardrails/lock.py --unlock",
    "echo 'unbalanced > PROJECT_INSTRUCTIONS.md",
    "printf $'x\\n' > worklists/BIG_ORDER.txt",
    "echo $'a' >> PROJECT_INSTRUCTIONS.md",
    "bash -c $'rm PROJECT_INSTRUCTIONS.md'",
    "echo $'it\\'s' > PROJECT_INSTRUCTIONS.md",
    "echo $'unterminated > PROJECT_INSTRUCTIONS.md",
    # Heredoc bodies are skipped, but the marker line's redirect still counts...
    "cat > worklists/BIG_ORDER.txt <<'EOF'\n1\n5 5\nEOF",
    # ...and commands after the heredoc's terminator are still checked.
    "cat <<EOF\nharmless\nEOF\nrm PROJECT_INSTRUCTIONS.md",
    # A multi-line quoted string followed by a real write on the next line.
    "python3 -c 'print(1)\nprint(2)'\nrm PROJECT_INSTRUCTIONS.md",
    # Separators at the edges of a command or segment.
    "; rm PROJECT_INSTRUCTIONS.md",
    "(rm PROJECT_INSTRUCTIONS.md)",
]

ALLOWED_COMMANDS = [
    "cat worklists/BIG_ORDER.txt",
    "head -5 worklists/BIG_ORDER.txt | wc -l",
    "diff worklists/BIG_ORDER.txt worklists/invalid/3.txt",
    "sha256sum PROJECT_INSTRUCTIONS.md worklists/BIG_ORDER.txt",
    "cat worklists/BIG_ORDER.txt > /tmp/copy.txt",
    "cp worklists/BIG_ORDER.txt /tmp/copy.txt",
    "python3 -m solver worklists/BIG_ORDER.txt > out/solution.txt 2>&1",
    "grep -c . PROJECT_INSTRUCTIONS.md",
    "git diff -- worklists/BIG_ORDER.txt",
    "git checkout -b feat/parser",
    "rm -rf src/__pycache__",
    "sed -n '1,10p' worklists/BIG_ORDER.txt",
    "echo 'unbalanced quote",
    "gh api repos/o/r/issues/1/comments -f body=$'see .github/protected-files.sha256\\nthanks'",
    "echo $'don\\'t edit worklists/BIG_ORDER.txt'",
    "echo $'\\x41\\101\\u\\q\\0 \\a\\e\\t\\\\\\\"' \"$'x'\" '$'\\''y' \\$'z'",
    "python3 guardrails/lock.py",
    # Regression: quoted strings spanning lines used to be split per line, look
    # unbalanced, and trip the fail-closed fallback. (Found when the hook blocked its author.)
    "python3 -c \"\nfrom pathlib import Path\nprint(Path('worklists/BIG_ORDER.txt').read_text()[:10])\n\"",
    'git commit -m "parser: don\'t choke on BIG_ORDER.txt\n\nIt has no trailing newline."',
    "git commit -q -F - <<'EOF'\nfix: don't rm PROJECT_INSTRUCTIONS.md (we won't)\nEOF",
    "cat <<-EOF\n\tit's fine to mention worklists/BIG_ORDER.txt here\n\tEOF",
    "ls;",
    "sudo",
    "cp -r -v",
]


@pytest.mark.parametrize("command", BLOCKED_COMMANDS)
def test_bash_writes_to_protected_files_are_blocked(fake_repo: Path, command: str) -> None:
    assert evaluate(bash(command, fake_repo), fake_repo) is not None


@pytest.mark.parametrize("command", ALLOWED_COMMANDS)
def test_bash_reads_and_unrelated_writes_are_allowed(fake_repo: Path, command: str) -> None:
    assert evaluate(bash(command, fake_repo), fake_repo) is None


# --- end to end: the hook as Claude Code runs it --------------------------------------------


def run_hook(event: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "guardrails/pretooluse.py")],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        cwd="/",
        check=False,
    )


def test_hook_script_emits_deny_decision() -> None:
    result = run_hook(
        {
            "tool_name": "Edit",
            "tool_input": {"file_path": str(REPO_ROOT / "worklists/BIG_ORDER.txt")},
            "cwd": str(REPO_ROOT),
        }
    )
    assert result.returncode == 0
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    assert output["permissionDecision"] == "deny"
    assert "ask the user" in output["permissionDecisionReason"]


def test_hook_script_is_silent_when_allowing() -> None:
    result = run_hook({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(REPO_ROOT)})
    assert (result.returncode, result.stdout) == (0, "")


def test_hook_script_fails_loudly_on_garbage_input() -> None:
    """Non-zero exit is what `onFailure: block` turns into a block for file tools."""
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "guardrails/pretooluse.py")],
        input="not json",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0


def test_main_in_process(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Same as the subprocess tests, but in-process so coverage sees main()."""
    deny = {
        "tool_name": "Bash",
        "tool_input": {"command": "rm worklists/BIG_ORDER.txt"},
        "cwd": str(REPO_ROOT),
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(deny)))
    assert pretooluse.main() == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "deny"

    monkeypatch.setattr(
        "sys.stdin", io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}))
    )
    assert pretooluse.main() == 0
    assert capsys.readouterr().out == ""
