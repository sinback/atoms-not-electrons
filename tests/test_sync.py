"""The git-sync hook lets one git command update protected files, then locks them again (#17).

These tests drive real git repos and the real lock. Where `chattr +i` isn't available
(non-root CI runners), the lock is `chmod a-w` only, which git ignores anyway, so the
immutability assertions are skipped there but the rest of the flow still runs.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
from pathlib import Path

import pytest

from guardrails import sync
from guardrails.lock import _is_immutable, lock, unlock
from guardrails.manifest import MANIFEST_RELPATH, protected_relpaths
from guardrails.pretooluse import evaluate
from guardrails.sync import Sync, check, files_to_unlock, main, parse_sync

ORDER = "worklists/BIG_ORDER.txt"
INSTRUCTIONS = "PROJECT_INSTRUCTIONS.md"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)


def commit(repo: Path, message: str, files: dict[str, str | None]) -> str:
    """Commit `files` (None deletes) on the current branch, with the lock lifted meanwhile."""
    unlock(repo, list(files))
    for rel, text in files.items():
        if text is None:
            git(repo, "rm", "-q", rel)
        else:
            (repo / rel).write_text(text)
            git(repo, "add", rel)
    assert git(repo, "commit", "-qm", message).returncode == 0
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def publish(repo: Path) -> None:
    """Pretend the current HEAD was merged to main and fetched: origin/main points at it."""
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


@pytest.fixture
def repo(fake_repo: Path):
    git(fake_repo, "init", "-q", "-b", "main")
    git(fake_repo, "config", "user.email", "test@example.com")
    git(fake_repo, "config", "user.name", "test")
    git(fake_repo, "add", "-A")
    git(fake_repo, "commit", "-qm", "initial")
    publish(fake_repo)
    yield fake_repo
    subprocess.run(["chattr", "-R", "-i", str(fake_repo)], capture_output=True, check=False)
    subprocess.run(["chmod", "-R", "u+w", str(fake_repo)], capture_output=True, check=False)


@pytest.fixture
def has_chattr(repo: Path) -> bool:
    probe = repo / "probe"
    probe.write_text("")
    ok = subprocess.run(["chattr", "+i", str(probe)], capture_output=True, check=False).returncode == 0
    subprocess.run(["chattr", "-i", str(probe)], capture_output=True, check=False)
    probe.unlink()
    return ok


def hook(repo: Path, event_name: str, command: str, tool_use_id: str = "t1", **extra) -> str:
    """Run the hook's CLI entry point with this event; return what it printed."""
    event = {
        "hook_event_name": event_name,
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_use_id": tool_use_id,
        "cwd": str(repo),
        **extra,
    }
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert main(io.StringIO(json.dumps(event)), root=repo) == 0
    return out.getvalue()


def synced(repo: Path, command: str, tool_use_id: str = "t1", post: str = "PostToolUse") -> str:
    """The whole hook sequence around one Bash call, as Claude Code runs it."""
    hook(repo, "PreToolUse", command, tool_use_id)
    subprocess.run(command, shell=True, cwd=repo, capture_output=True, check=False)
    return hook(repo, post, command, tool_use_id)


def state_file(repo: Path) -> Path:
    return Path(git(repo, "rev-parse", "--absolute-git-dir").stdout.strip()) / sync.STATE_FILENAME


@pytest.fixture
def new_pin(repo: Path) -> Path:
    """main has moved on: BIG_ORDER.txt has new content on origin/main; we're on the old commit."""
    git(repo, "checkout", "-qb", "next")
    commit(repo, "new pin", {ORDER: "2\n6 6\n"})
    publish(repo)
    git(repo, "checkout", "-q", "main")
    lock(repo)
    return repo


# --- the problem in #17, and the fix ---------------------------------------------------------


def test_without_the_hook_checkout_exits_0_but_leaves_the_locked_file_stale(
    new_pin: Path, has_chattr
) -> None:
    """The trap in #17 (seen with git 2.43): checkout moves HEAD and reports success."""
    if not has_chattr:
        pytest.skip("needs chattr +i")
    result = git(new_pin, "checkout", "-q", "next")
    assert result.returncode == 0, result.stderr
    assert "unable to unlink" in result.stderr
    assert git(new_pin, "branch", "--show-current").stdout.strip() == "next"
    assert (new_pin / ORDER).read_text() == "1\n5 5\n"  # the old content, now a "local change"
    assert any("differ from HEAD" in p for p in check(new_pin, protected_relpaths(new_pin)))


def test_without_the_hook_merge_fails_and_rolls_back(new_pin: Path, has_chattr) -> None:
    if not has_chattr:
        pytest.skip("needs chattr +i")
    result = git(new_pin, "merge", "-q", "--ff-only", "origin/main")
    assert result.returncode != 0
    assert "unable to unlink" in result.stderr
    assert git(new_pin, "rev-parse", "HEAD").stdout == git(new_pin, "rev-parse", "main").stdout


def test_hook_lets_a_lone_sync_update_the_file_then_relocks(new_pin: Path, has_chattr) -> None:
    command = "git merge -q --ff-only origin/main"
    hook(new_pin, "PreToolUse", command)
    assert state_file(new_pin).exists()
    assert not _is_immutable(new_pin / ORDER)
    if has_chattr:
        assert _is_immutable(new_pin / INSTRUCTIONS), "files the sync doesn't change stay locked"
    subprocess.run(command, shell=True, cwd=new_pin, check=True, capture_output=True)
    assert hook(new_pin, "PostToolUse", command) == ""  # nothing to warn about
    assert (new_pin / ORDER).read_text() == "2\n6 6\n"
    assert not state_file(new_pin).exists()
    if has_chattr:
        assert _is_immutable(new_pin / ORDER)


def test_post_tool_use_failure_also_relocks(new_pin: Path, has_chattr) -> None:
    hook(new_pin, "PreToolUse", "git checkout next")
    hook(new_pin, "PostToolUseFailure", "git checkout next", error="Exit code 1")
    assert not state_file(new_pin).exists()
    if has_chattr:
        assert _is_immutable(new_pin / ORDER)


def test_next_pre_tool_use_heals_a_sync_that_got_no_post_event(new_pin: Path, has_chattr) -> None:
    """A permission denial or an Esc fires no post-tool event, so the next call relocks."""
    hook(new_pin, "PreToolUse", "git checkout next", tool_use_id="denied")
    hook(new_pin, "PreToolUse", "ls", tool_use_id="next-call")
    assert not state_file(new_pin).exists()
    if has_chattr:
        assert _is_immutable(new_pin / ORDER)


def test_another_calls_post_event_leaves_the_sync_alone(new_pin: Path) -> None:
    hook(new_pin, "PreToolUse", "git checkout next", tool_use_id="sync")
    hook(new_pin, "PostToolUse", "ls", tool_use_id="other")
    assert state_file(new_pin).exists()
    hook(new_pin, "PostToolUse", "git checkout next", tool_use_id="sync")
    assert not state_file(new_pin).exists()


@pytest.mark.parametrize(
    "command",
    [
        "ls",
        "git checkout main",  # changes no protected file
        "git checkout no-such-branch",
        "git checkout next && echo hi",
        "git checkout next; python3 -c 'pass'",
    ],
)
def test_nothing_is_unlocked_unless_a_lone_sync_changes_protected_files(new_pin: Path, command: str) -> None:
    hook(new_pin, "PreToolUse", command)
    assert not state_file(new_pin).exists()


def test_sync_in_another_checkout_is_not_ours(new_pin: Path, tmp_path_factory) -> None:
    other = tmp_path_factory.mktemp("elsewhere")
    git(other, "init", "-q")
    hook(new_pin, "PreToolUse", "git checkout next", cwd=str(other))
    assert not state_file(new_pin).exists()


def test_a_word_that_is_also_a_path_never_unlocks(new_pin: Path) -> None:
    git(new_pin, "branch", "src")  # `src` is both a branch and a directory
    assert files_to_unlock(new_pin, Sync("checkout", "src"), new_pin) == []


def test_rebase_also_counts_files_our_own_commits_touched(repo: Path) -> None:
    git(repo, "checkout", "-qb", "mine")
    commit(repo, "ours", {INSTRUCTIONS: "# changed here\n"})
    commit(repo, "back", {INSTRUCTIONS: "# instructions\n"})  # same as main again
    assert files_to_unlock(repo, Sync("checkout", "main"), repo) == []
    assert files_to_unlock(repo, Sync("rebase", "main"), repo) == [INSTRUCTIONS]


# --- after the sync: warnings and manifest changes --------------------------------------------


def test_content_never_on_origin_main_is_flagged(repo: Path) -> None:
    git(repo, "checkout", "-qb", "sneaky")
    commit(repo, "tamper", {ORDER: "tampered\n"})
    git(repo, "checkout", "-q", "main")
    lock(repo)
    out = synced(repo, "git checkout sneaky")
    context = json.loads(out)["hookSpecificOutput"]
    assert context["hookEventName"] == "PostToolUse"
    assert f"never committed on origin/main: {ORDER}" in context["additionalContext"]


def test_missing_origin_main_is_reported(new_pin: Path) -> None:
    git(new_pin, "update-ref", "-d", "refs/remotes/origin/main")
    out = synced(new_pin, "git checkout next")
    assert "origin/main isn't available" in out


def test_trusted_manifest_dropping_a_pin_releases_that_file(repo: Path, has_chattr) -> None:
    manifest = (repo / MANIFEST_RELPATH).read_text()
    git(repo, "checkout", "-qb", "unpin")
    kept = "".join(line + "\n" for line in manifest.splitlines() if INSTRUCTIONS not in line)
    commit(repo, "unpin", {MANIFEST_RELPATH: kept})
    publish(repo)
    git(repo, "checkout", "-q", "main")
    lock(repo)
    assert synced(repo, "git checkout unpin") == ""
    assert not _is_immutable(repo / INSTRUCTIONS)
    (repo / INSTRUCTIONS).write_text("writable again\n")
    if has_chattr:
        assert _is_immutable(repo / MANIFEST_RELPATH)


def test_untrusted_manifest_dropping_a_pin_releases_nothing(repo: Path, has_chattr) -> None:
    manifest = (repo / MANIFEST_RELPATH).read_text()
    git(repo, "checkout", "-qb", "unpin")
    kept = "".join(line + "\n" for line in manifest.splitlines() if INSTRUCTIONS not in line)
    commit(repo, "unpin", {MANIFEST_RELPATH: kept})
    git(repo, "checkout", "-q", "main")
    lock(repo)
    out = synced(repo, "git checkout unpin")
    assert f"files dropped from the manifest stay locked: {INSTRUCTIONS}" in out
    if has_chattr:
        assert _is_immutable(repo / INSTRUCTIONS)


def test_unreadable_manifest_after_sync_relocks_and_warns(repo: Path) -> None:
    git(repo, "checkout", "-qb", "nomanifest")
    commit(repo, "drop manifest", {MANIFEST_RELPATH: None})
    git(repo, "checkout", "-q", "main")
    lock(repo)
    out = synced(repo, "git checkout nomanifest", post="PostToolUseFailure")
    assert "manifest can't be read" in out
    assert json.loads(out)["hookSpecificOutput"]["hookEventName"] == "PostToolUseFailure"


def test_corrupt_state_file_still_relocks(new_pin: Path) -> None:
    hook(new_pin, "PreToolUse", "git checkout next")
    state_file(new_pin).write_text("not json")
    hook(new_pin, "PostToolUse", "git checkout next")
    assert not state_file(new_pin).exists()


def test_missing_protected_file_is_not_called_untrusted(repo: Path) -> None:
    (repo / INSTRUCTIONS).unlink()
    assert sync._never_on_trusted_ref(repo, INSTRUCTIONS) is False


# --- parsing ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git checkout main", Sync("checkout", "main")),
        ("git checkout -q --detach origin/main", Sync("checkout", "origin/main")),
        ("git checkout -b feat/x origin/main", Sync("checkout", "origin/main")),
        ("git switch -c feat/x origin/main", Sync("switch", "origin/main")),
        ("git merge --ff-only origin/main", Sync("merge", "origin/main")),
        ("git merge --no-edit FETCH_HEAD", Sync("merge", "FETCH_HEAD")),
        ("git reset --hard origin/main", Sync("reset", "origin/main")),
        ("git rebase origin/main", Sync("rebase", "origin/main")),
    ],
)
def test_lone_sync_commands_are_recognized(command: str, expected: Sync) -> None:
    assert parse_sync(command) == expected


@pytest.mark.parametrize(
    "command",
    [
        "git pull",  # target unknown until it fetches
        "git checkout",
        "git checkout -b",
        "git checkout -b feat/x",  # no target: nothing changes
        "git checkout main -- PROJECT_INSTRUCTIONS.md",
        "git checkout main PROJECT_INSTRUCTIONS.md",
        "git reset origin/main",  # only --hard moves files
        "git rebase -i origin/main",
        "git -C elsewhere checkout main",
        "sudo git checkout main",
        "bash -c 'git checkout main'",
        "git checkout main > log.txt",
        "git checkout main | cat",
        "git checkout main && rm -rf x",
        "git checkout 'unbalanced",
    ],
)
def test_anything_else_is_not_a_sync(command: str) -> None:
    assert parse_sync(command) is None


# --- robustness and the guard against running it by hand --------------------------------------


def test_not_a_git_repo_is_a_no_op(fake_repo: Path) -> None:
    hook(fake_repo, "PreToolUse", "git checkout main")
    assert hook(fake_repo, "PostToolUse", "git checkout main") == ""


def test_git_missing_is_a_no_op(repo: Path, monkeypatch) -> None:
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", no_git)
    assert sync._git(repo, "status") is None
    assert hook(repo, "PreToolUse", "git checkout main") == ""


def test_other_tools_are_ignored(repo: Path) -> None:
    event = {"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {}}
    assert main(io.StringIO(json.dumps(event)), root=repo) == 0


def test_bad_input_never_fails_the_call(repo: Path, capsys) -> None:
    assert main(io.StringIO("not json"), root=repo) == 0
    assert "guardrails/sync.py" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command",
    [
        "python3 guardrails/sync.py < forged.json",
        "echo '{}' | python3 /abs/path/guardrails/sync.py",
        "python3 -m guardrails.sync",
    ],
)
def test_pretooluse_refuses_running_the_hook_by_hand(fake_repo: Path, command: str) -> None:
    event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(fake_repo)}
    assert "by hand" in (evaluate(event, fake_repo) or "")


def test_pretooluse_still_allows_talking_about_it(fake_repo: Path) -> None:
    command = 'git commit -m "guardrails/sync.py: relock after a sync"'
    event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(fake_repo)}
    assert evaluate(event, fake_repo) is None


def test_runs_as_a_hook_script(repo: Path) -> None:
    """The hook runner executes the file directly, so its sys.path bootstrap must work."""
    script = Path(__file__).resolve().parents[1] / "guardrails/sync.py"
    event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}
    result = subprocess.run(
        ["python3", str(script)], input=json.dumps(event), capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
