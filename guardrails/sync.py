"""Claude Code hook: let a lone git sync update protected files, then lock them again.

The SessionStart lock (guardrails/lock.py) sets `chattr +i` on protected files with
whatever content they have at session start. If a protected file changes on `main`
mid-session (a new pin is merged, say), git can't replace the locked file. Worse, the
git we tested (`git checkout`, as root) prints "unable to unlink old ..." yet exits 0
and moves HEAD, leaving the stale content looking like a local modification (#17).

This hook handles three events (see .claude/README.md for the hook semantics behind
this design, with what we read in the docs and what we tested):

  PreToolUse (Bash)
      1. Self-heal: if an earlier sync left its files unlocked (no post-tool event
         fires after a permission denial or an Esc), relock them first.
      2. If the command is one git sync command on its own (checkout/switch/merge/
         `reset --hard`/rebase of a ref that resolves now), clear `chattr +i` on just
         the protected files that differ between HEAD and that ref, keeping `chmod a-w`.
         The plan is written to the git dir *before* unlocking, so a crash heals too.
  PostToolUse / PostToolUseFailure (Bash)
      Relock with the manifest that is now checked out. Fully unlock files that
      dropped out of it, if that manifest has been on origin/main. Then warn
      Claude (additionalContext) if a protected file differs from HEAD, or has
      content that never appeared on origin/main.

Fails safe: any error leaves files locked (or relocks them later), never the reverse.
Always exits 0 and never blocks a command: guardrails/pretooluse.py does the blocking.
`git pull` isn't handled (its target is unknown until it fetches): use `git fetch`, then
one of the commands above on its own.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guardrails.lock import lift_immutable, lock, unlock
from guardrails.manifest import MANIFEST_RELPATH, REPO_ROOT, protected_relpaths
from guardrails.pretooluse import segments

STATE_FILENAME = "guardrails-sync.json"
TRUSTED_REF = "origin/main"

QUIET = {"-q", "--quiet"}
# Per subcommand: flags allowed (no value), flags that take the next word as a branch
# name, and flags that must be present. Anything else and we don't unlock.
GRAMMAR: dict[str, tuple[set[str], set[str], set[str]]] = {
    "checkout": (QUIET | {"--detach"}, {"-b", "-B"}, set()),
    "switch": (QUIET | {"--detach"}, {"-c", "-C"}, set()),
    "merge": (QUIET | {"--ff", "--ff-only", "--no-ff", "--no-edit"}, set(), set()),
    "reset": (QUIET | {"--hard"}, set(), {"--hard"}),
    "rebase": (QUIET, set(), set()),
}


@dataclass(frozen=True)
class Sync:
    subcommand: str
    ref: str


def parse_sync(command: str) -> Sync | None:
    """Recognize one git sync command standing alone, e.g. `git merge --ff-only origin/main`.

    Anything compound (`&&`, `;`, pipes, redirects), wrapped (`sudo`, `env`, `bash -c`),
    or with an unknown flag, a pathspec or `--` is rejected: the unlock window must hold
    git and nothing else.
    """
    try:
        parts = list(segments(command))
    except ValueError:
        return None
    if len(parts) != 1:
        return None
    tokens = parts[0]
    if len(tokens) < 3 or tokens[0] != "git" or tokens[1] not in GRAMMAR:
        return None
    plain, takes_name, required = GRAMMAR[tokens[1]]
    seen: set[str] = set()
    positional: list[str] = []
    words = iter(tokens[2:])
    for word in words:
        if word in plain:
            seen.add(word)
        elif word in takes_name:
            if next(words, None) is None:
                return None
        elif word.startswith("-") or set(word) & set("<>&|"):
            return None
        else:
            positional.append(word)
    if len(positional) != 1 or not required <= seen:
        return None
    return Sync(tokens[1], positional[0])


def _git(root: Path, *args: str) -> str | None:
    """stdout of `git -C root ...`, or None if it fails."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _lines(text: str | None) -> list[str]:
    return [line for line in (text or "").splitlines() if line]


def _state_path(root: Path) -> Path | None:
    git_dir = _git(root, "rev-parse", "--absolute-git-dir")
    return Path(git_dir.strip()) / STATE_FILENAME if git_dir else None


def files_to_unlock(root: Path, sync: Sync, cwd: Path) -> list[str]:
    """The protected files this sync may rewrite: those differing between HEAD and the target.

    If HEAD and the target agree on a file, a checkout, reset or merge leaves it alone.
    A rebase also replays our own commits, so any file one of them touched counts too.
    """
    if (cwd / sync.ref).exists():
        return []  # `git checkout <path>` restores a file; never unlock for an ambiguous word
    target = _git(root, "rev-parse", "--verify", "--quiet", f"{sync.ref}^{{commit}}")
    if target is None:
        return []
    target = target.strip()
    protected = protected_relpaths(root)
    changed = set(_lines(_git(root, "diff", "--name-only", "HEAD", target, "--", *protected)))
    if sync.subcommand == "rebase" and (base := _git(root, "merge-base", "HEAD", target)):
        # Replaying our commits rewrites every file any of them touched, even if a later
        # commit put it back, so union the per-commit lists rather than one net diff.
        log = _git(root, "log", "--format=", "--name-only", f"{base.strip()}..HEAD", "--", *protected)
        changed |= set(_lines(log))
    return sorted(changed)


def on_pre_tool_use(event: dict, root: Path) -> None:
    state_path = _state_path(root)
    if state_path is None:
        return
    if state_path.exists():
        finish(root, state_path)  # a sync that never got its post-tool event
    sync = parse_sync((event.get("tool_input") or {}).get("command", ""))
    cwd = Path(event.get("cwd") or os.getcwd())
    toplevel = _git(cwd, "rev-parse", "--show-toplevel")
    if sync is None or toplevel is None or Path(toplevel.strip()).resolve() != root.resolve():
        return  # not a sync, or a sync in another checkout (a worktree has its own lock)
    unlocking = files_to_unlock(root, sync, cwd)
    if not unlocking:
        return
    state = {
        "tool_use_id": event.get("tool_use_id"),
        "unlocked": unlocking,
        "protected_before": protected_relpaths(root),
    }
    state_path.write_text(json.dumps(state))
    # Known gap, on the backlog as #54: while git runs, these files are guarded only by
    # `chmod a-w`, which root ignores. A tool call running in parallel with this one can
    # write them in that window (guardrails/pretooluse.py still screens its command, and
    # the protected-files PR check catches the result). The opposite can happen too: a
    # parallel call's self-heal above relocks mid-sync, and git fails safe. See #54.
    lift_immutable(root, unlocking)


def finish(root: Path, state_path: Path) -> list[str]:
    """Relock after a sync and return warnings for Claude. Always removes the state file."""
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    warnings: list[str] = []
    try:
        protected_now = protected_relpaths(root)
    except (OSError, ValueError) as exc:
        # The checked-out manifest is unreadable: relock everything this sync touched.
        lock(root, [*state.get("unlocked", []), MANIFEST_RELPATH])
        state_path.unlink(missing_ok=True)
        return [f"the protected-file manifest can't be read after the sync ({exc})"]
    lock(root)
    dropped = sorted(set(state.get("protected_before", [])) - set(protected_now))
    if dropped and _never_on_trusted_ref(root, MANIFEST_RELPATH):
        lock(root, dropped)  # an untrusted manifest doesn't get to release anything
        warnings.append(f"files dropped from the manifest stay locked: {', '.join(dropped)}")
    elif dropped:
        unlock(root, dropped)  # no longer protected; a stale +i would block later checkouts
    warnings += check(root, protected_now)
    state_path.unlink(missing_ok=True)
    return warnings


def _never_on_trusted_ref(root: Path, rel: str) -> bool:
    """True if the checked-out content of `rel` has never been committed on origin/main."""
    blob = _git(root, "hash-object", "--", rel)
    if blob is None:
        return False  # missing file: the HEAD comparison in check() reports it
    history = _git(root, "log", "--full-history", "--format=", "--raw", "--no-abbrev", TRUSTED_REF, "--", rel)
    # --raw lines look like ":100644 100644 <old blob> <new blob> M\t<path>"
    seen = {line.split()[3] for line in _lines(history) if line.startswith(":")}
    return blob.strip() not in seen


def check(root: Path, protected: list[str]) -> list[str]:
    """Problems with the protected files as checked out now (empty list: all good)."""
    problems = []
    stale = _lines(_git(root, "diff", "--name-only", "HEAD", "--", *protected))
    if stale:
        problems.append(
            f"these protected files differ from HEAD, so git couldn't update them: {', '.join(stale)}"
        )
    if _git(root, "rev-parse", "--verify", "--quiet", TRUSTED_REF) is None:
        problems.append(f"{TRUSTED_REF} isn't available, so protected content wasn't checked against it")
    else:
        unknown = [rel for rel in protected if _never_on_trusted_ref(root, rel)]
        if unknown:
            problems.append(f"content never committed on {TRUSTED_REF}: {', '.join(unknown)}")
    return problems


def on_post_tool_use(event: dict, root: Path) -> list[str]:
    state_path = _state_path(root)
    if state_path is None or not state_path.exists():
        return []
    try:
        owner = json.loads(state_path.read_text()).get("tool_use_id")
    except (OSError, ValueError):
        owner = None
    if owner is not None and owner != event.get("tool_use_id"):
        return []  # another call's sync is still running; its own post-tool event relocks
    return finish(root, state_path)


def main(stdin=None, root: Path = REPO_ROOT) -> int:
    try:
        event = json.load(stdin or sys.stdin)
        if event.get("tool_name") != "Bash":
            return 0
        name = event.get("hook_event_name", "")
        if name == "PreToolUse":
            on_pre_tool_use(event, root)
        elif name in ("PostToolUse", "PostToolUseFailure"):
            warnings = on_post_tool_use(event, root)
            if warnings:
                text = (
                    "Guardrails, after a git sync: "
                    + "; ".join(warnings)
                    + ". Protected files are locked again. Don't work around this; tell the user."
                )
                print(json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}))
    except Exception as exc:
        print(f"guardrails/sync.py: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
