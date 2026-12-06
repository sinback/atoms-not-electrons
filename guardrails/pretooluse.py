"""Claude Code PreToolUse hook: refuse tool calls that would modify protected files.

Reads the hook event JSON on stdin. To block, prints a JSON decision with
permissionDecision "deny" and a reason the agent sees; to allow, prints
nothing. Exits 0 either way: a crash (non-zero exit) is treated as a block
for file tools via `onFailure: "block"` in .claude/settings.json.

File tools (Edit/Write/MultiEdit/NotebookEdit) are checked exactly, by
resolved path. Bash is checked heuristically: we tokenize the command and
look for writes aimed at a protected file (redirects, in-place editors,
rm/mv/chmod/chattr/..., copy destinations, git checkout/restore, the lock
script's --unlock, and running the sync hook by hand). A determined agent can still get around a
heuristic, e.g. with `python -c "open(...)"`; that's what the immutable-file
lock and the PR check are for. This layer catches mistakes early and
explains why they're blocked.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path

if __package__ in (None, ""):  # executed as a script by the hook runner
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guardrails.manifest import REPO_ROOT, protected_relpaths

FILE_TOOL_PATH_KEYS = {
    "Edit": "file_path",
    "Write": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}

# Commands that modify (or destroy) every path they're given, including directories' contents.
MUTATES_ALL_ARGS = {"rm", "mv", "truncate", "chmod", "chown", "chgrp", "chattr", "touch", "shred", "unlink"}
# Commands whose last argument is a write destination.
WRITES_LAST_ARG = {"cp", "ln", "install", "rsync"}
# Commands that edit files in place when given -i / --in-place.
IN_PLACE_EDITORS = {"sed", "perl", "ruby"}
GIT_MUTATING_SUBCOMMANDS = {"rm", "mv", "checkout", "restore"}
# Prefixes that run the command that follows them.
WRAPPERS = {"sudo", "env", "command", "nohup", "time", "xargs", "exec", "builtin"}
SHELLS = {"sh", "bash", "zsh", "dash"}
GLOB_CHARS = set("*?[")


class Protected:
    """The protected paths, with helpers for matching shell tokens against them."""

    def __init__(self, root: Path, cwd: Path) -> None:
        self.root = root
        self.cwd = cwd
        self.relpaths = protected_relpaths(root)
        self.abspaths = {os.path.realpath(root / rel) for rel in self.relpaths}
        self.basenames = {Path(rel).name for rel in self.relpaths}

    def _resolve(self, token: str) -> str:
        return os.path.realpath(self.cwd / os.path.expanduser(token))

    def is_file(self, path: str) -> bool:
        """Exact check for file-tool paths."""
        return self._resolve(path) in self.abspaths

    def named_by(self, token: str) -> bool:
        """Does this shell word name a protected file (by path, basename, or glob)?"""
        if not token or token.startswith("-"):
            return False
        name = Path(token).name
        if name in self.basenames or self._resolve(token) in self.abspaths:
            return True
        if GLOB_CHARS & set(token):
            return any(fnmatch.fnmatch(b, name) for b in self.basenames) or any(
                fnmatch.fnmatch(a, self._resolve(token)) for a in self.abspaths
            )
        return False

    def covered_by(self, token: str) -> bool:
        """Like named_by, but a directory that contains a protected file also counts."""
        if self.named_by(token):
            return True
        if not token or token.startswith("-"):
            return False
        target = self._resolve(token)
        return any(a.startswith(target.rstrip(os.sep) + os.sep) for a in self.abspaths)


HEREDOC_RE = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _strip_heredoc_bodies(command: str) -> str:
    """Drop heredoc bodies: they're data fed to a command, not commands themselves.

    The line holding the `<<EOF` marker is kept, so `cat > protected <<EOF` is still
    caught by its redirect.
    """
    kept: list[str] = []
    pending: list[tuple[str, bool]] = []  # (terminator, allow_leading_tabs) still open
    for line in command.split("\n"):
        if pending:
            terminator, tabs_ok = pending[0]
            if (line.lstrip("\t") if tabs_ok else line) == terminator:
                pending.pop(0)
            continue
        kept.append(line)
        pending.extend((m.group(3), m.group(1) == "-") for m in HEREDOC_RE.finditer(line))
    return "\n".join(kept)


ANSI_C_SIMPLE_ESCAPES = {
    "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r",
    "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?",
}  # fmt: skip
ANSI_C_NUMERIC_ESCAPE_RE = re.compile(r"x[0-9A-Fa-f]{1,2}|[0-7]{1,3}")


def _decode_ansi_c(body: str) -> str:
    """Decode the backslash escapes of a `$'...'` body the way bash does (unknown ones stay literal)."""
    out: list[str] = []
    i = 0
    while i < len(body):
        if body[i] != "\\" or i + 1 == len(body):
            out.append(body[i])
            i += 1
        elif body[i + 1] in ANSI_C_SIMPLE_ESCAPES:
            out.append(ANSI_C_SIMPLE_ESCAPES[body[i + 1]])
            i += 2
        elif m := ANSI_C_NUMERIC_ESCAPE_RE.match(body, i + 1):
            digits = m.group()
            code = int(digits[1:], 16) if digits[0] == "x" else int(digits, 8)
            out.append(chr(code & 0xFF) if code else "")  # bash stops a string at NUL; drop it
            i = m.end()
        else:
            out.append(body[i : i + 2])
            i += 2
    return "".join(out)


def _rewrite_ansi_c_strings(command: str) -> str:
    """Rewrite bash's `$'...'` strings as ordinary single-quoted strings.

    shlex doesn't know `$'...'`, so `$'don\\'t'` would look unbalanced. Only a `$'` outside
    any other quoting starts one; plain '...' and "..." strings are left untouched. An
    unterminated `$'` is left as is, so the caller still fails closed on it.
    """
    out: list[str] = []
    i, n = 0, len(command)
    quote = ""  # the quote character we're inside, or ""
    while i < n:
        ch = command[i]
        if quote == "'":
            quote = "" if ch == "'" else quote
        elif ch == "\\" and i + 1 < n:
            out.append(command[i : i + 2])
            i += 2
            continue
        elif quote == '"':
            quote = "" if ch == '"' else quote
        elif ch in "'\"":
            quote = ch
        elif command.startswith("$'", i):
            j = i + 2
            while j < n and command[j] != "'":
                j += 2 if command[j] == "\\" else 1
            if j < n:
                out.append(shlex.quote(_decode_ansi_c(command[i + 2 : j])))
                i = j + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_separator(token: str) -> bool:
    """`;`, `&&`, `|`, `||`, `&`, parentheses and unquoted newlines all end a simple command."""
    return bool(token) and set(token) <= set(";&|()\n")


def segments(command: str) -> Iterator[list[str]]:
    """Split a shell command into simple-command token lists (one per pipeline stage, line, etc.).

    The whole command is tokenized at once, so quoted strings may span lines
    (multi-line `python -c` scripts, commit messages). Unquoted newlines separate commands.
    """
    text = _rewrite_ansi_c_strings(_strip_heredoc_bodies(command))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    current: list[str] = []
    for token in lexer:  # may raise ValueError on unbalanced quotes
        if _is_separator(token):
            if current:
                yield current
            current = []
        else:
            current.append(token)
    if current:
        yield current


def _strip_wrappers(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens) and (
        tokens[i] in WRAPPERS or ("=" in tokens[i] and not tokens[i].startswith(("-", "=")))
    ):
        i += 1
    return tokens[i:]


def _redirect_targets(tokens: list[str]) -> list[str]:
    targets = []
    for i, tok in enumerate(tokens):
        # '>&' (as in 2>&1) duplicates a file descriptor; it doesn't name a file.
        if ">" in tok and set(tok) <= set("<>&|") and tok != ">&" and i + 1 < len(tokens):
            targets.append(tokens[i + 1])
    return targets


def _bash_violation(tokens: list[str], prot: Protected, depth: int = 0) -> str | None:
    """Return a description of the offending write, or None if this segment looks safe."""
    for target in _redirect_targets(tokens):
        if prot.named_by(target):
            return f"shell redirect into {target!r}"

    words = [t for t in tokens if not (set(t) <= set("<>&|0123456789") and t)]
    words = _strip_wrappers(words)
    if not words:
        return None
    head, args = Path(words[0]).name, words[1:]

    if head in SHELLS and "-c" in args and depth < 3:
        script = args[args.index("-c") + 1] if args.index("-c") + 1 < len(args) else ""
        return _bash_command_violation(script, prot, depth + 1)
    if head == "eval" and depth < 3:
        return _bash_command_violation(" ".join(args), prot, depth + 1)

    if head in MUTATES_ALL_ARGS:
        hits = [a for a in args if prot.covered_by(a)]
        if hits:
            return f"`{head}` on {hits[0]!r}"
    if head == "dd" and any(a.startswith("of=") and prot.named_by(a[3:]) for a in args):
        return "`dd of=` onto a protected file"
    if head == "tee" and any(prot.named_by(a) for a in args):
        return "`tee` into a protected file"
    if head in IN_PLACE_EDITORS:
        in_place = any(
            a == "--in-place"
            or a.startswith("--in-place=")
            or (a.startswith("-") and not a.startswith("--") and "i" in a)
            for a in args
        )
        if in_place and any(prot.named_by(a) for a in args):
            return f"in-place edit with `{head}`"
    if head in WRITES_LAST_ARG and len(args) >= 2:
        operands = [a for a in args if not a.startswith("-")]
        if operands:
            dest, sources = operands[-1], operands[:-1]
            if prot.named_by(dest) or (
                prot.covered_by(dest) and any(Path(s).name in prot.basenames for s in sources)
            ):
                return f"`{head}` with destination {dest!r}"
    if (
        head == "find"
        and any(a in ("-delete", "-exec", "-execdir") for a in args)
        and any(prot.covered_by(a) for a in args)
    ):
        return "`find` with -delete/-exec over a protected file"
    if head == "git" and args:
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub in GIT_MUTATING_SUBCOMMANDS:
            rest = args[args.index(sub) + 1 :]
            hits = [a for a in rest if prot.covered_by(a)]
            if hits:
                return f"`git {sub}` on {hits[0]!r}"
    if "--unlock" in args and any("guardrails" in w and "lock" in w for w in words):
        return "unlocking the protected-file lock"
    if head.startswith("python") and any(
        w == "guardrails.sync" or w.replace(os.sep, "/").endswith("guardrails/sync.py") for w in args
    ):
        # Only the hook runner may call it: fed a forged event, it would lift the lock.
        return "running the git-sync unlock hook by hand"
    return None


def _bash_command_violation(command: str, prot: Protected, depth: int = 0) -> str | None:
    try:
        parts = list(segments(command))
    except ValueError:
        # Unparseable (e.g. unbalanced quotes). Fail closed, but only if it mentions a protected file.
        if any(b in command for b in prot.basenames):
            return "an unparseable command that mentions a protected file"
        return None
    for tokens in parts:
        if (why := _bash_violation(tokens, prot, depth)) is not None:
            return why
    return None


def evaluate(event: dict, root: Path = REPO_ROOT) -> str | None:
    """Return a denial reason for this PreToolUse event, or None to allow it."""
    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    prot = Protected(root, Path(event.get("cwd") or os.getcwd()))

    if tool in FILE_TOOL_PATH_KEYS:
        path = tool_input.get(FILE_TOOL_PATH_KEYS[tool], "")
        if path and prot.is_file(path):
            return _reason(f"{tool} on {path!r}", prot)
    elif tool == "Bash":
        why = _bash_command_violation(tool_input.get("command", ""), prot)
        if why:
            return _reason(why, prot)
    return None


def _reason(what: str, prot: Protected) -> str:
    return (
        f"Blocked by repo guardrail: {what} would modify a protected file. "
        f"Protected files ({', '.join(prot.relpaths)}) are pinned by SHA-256 and must never be "
        "changed by an agent (see CLAUDE.md, 'Protected files'). Reading them is fine. "
        "If you believe one needs to change, stop and ask the user instead of working around this."
    )


def main() -> int:
    event = json.load(sys.stdin)
    reason = evaluate(event)
    if reason:
        json.dump(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            },
            sys.stdout,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
