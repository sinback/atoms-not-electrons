# `.claude/`: notes for whoever changes the hooks

`settings.json` can't explain itself: Claude Code's settings docs say settings files are **strict JSON**, and a `//` comment is a syntax error that's reported as a Settings Error at the next start. The notes live here instead. Read them before changing a hook. Hook semantics are subtle, and some of the design below exists only because of them.

Any change to `settings.json` or `guardrails/` fails the `protected-files` PR check by design; only the user can merge it, with a ruleset bypass (`CLAUDE.md`, "Editing the guardrails themselves").

## The hooks in `settings.json`

| Event | Matcher | Script | Job |
|---|---|---|---|
| `SessionStart` | — | `guardrails/lock.py` | Lock protected files: `chattr +i` plus `chmod a-w` (falls back to `chmod a-w` alone without chattr). |
| `PreToolUse` | `Edit\|Write\|MultiEdit\|NotebookEdit` | `guardrails/pretooluse.py` | Deny edits to protected paths. `onFailure: "block"`, so a crashing hook blocks every edit (fails closed). |
| `PreToolUse` | `Bash` | `guardrails/pretooluse.py` | Deny shell commands that look like writes to protected files (a heuristic). |
| `PreToolUse` | `Bash` | `guardrails/sync.py` | Relock anything a previous sync left unlocked; if this command is one git sync on its own, lift `chattr +i` on just the protected files it will change. |
| `PostToolUse` | `Bash` | `guardrails/sync.py` | Relock after that sync; warn Claude if a protected file differs from HEAD or has content never committed on `origin/main`. |
| `PostToolUseFailure` | `Bash` | `guardrails/sync.py` | Same, when the command failed. |

`sync.py` is in its own entries, not inside `pretooluse.py`, on purpose: `pretooluse.py` is a pure allow/deny function that fails closed, and a bug in the unlock logic shouldn't be able to block edits. `sync.py` never denies anything and fails safe instead: on any error, files stay locked or get relocked on the next Bash call.

## Why `sync.py` exists (#17)

The SessionStart lock freezes protected files with the content they have at session start. When a protected file or the manifest changes on `main` mid-session, git can't replace the locked file. We tested git 2.43.0 as root against a `chattr +i` file:

- `git checkout <ref>` prints `error: unable to unlink old '<file>': Operation not permitted`, **yet exits 0**. It moves HEAD and leaves the old content in place, so `git status` shows it as a local modification. Because the command "succeeded", the failure hook never fires.
- `git merge --ff-only <ref>` prints the same error, exits 1, and leaves HEAD where it was.
- `chmod a-w` alone doesn't stop git at all: git replaces a file by unlinking it and writing a new one, and unlinking depends on the *directory's* permissions. Root ignores permission bits anyway. The new file gets mode 0644, which is why the relock runs the full `lock()` again.

`tests/test_sync.py` pins the first two behaviors, so an upgrade of git that changes them shows up as a test failure.

## Claude Code hook semantics this design relies on

From the hooks reference (`code.claude.com/docs/en/hooks`) and the settings page, read on 2026-12-06. These are paraphrases; re-check the docs before changing anything that depends on them, since the product moves faster than these notes.

**When each event fires**

- **`PreToolUse`** runs before every tool call, whether or not it needs permission. Deny and ask rules are still evaluated whatever the hook returns.
- **`PostToolUse`** runs only after a tool call *succeeds*.
- **`PostToolUseFailure`** runs when a tool that started executing fails. Its input includes `tool_use_id` and an `error` string; for Bash, that starts with `Exit code N`. It takes the same tool-name matchers as `PostToolUse`.
- **No post-tool event fires** in two cases, and these are the reason for the self-heal at the start of every Bash `PreToolUse`:
  - **A permission denial.** You deny a prompt, or a deny rule matches: `PreToolUse` has already run (and may have unlocked files), but neither `PostToolUse` nor `PostToolUseFailure` fires. `PermissionDenied` doesn't help either; it fires only for auto mode's classifier denials, not dialogs or deny rules.
  - **Cancelling a running tool (Esc).** `PostToolUseFailure` doesn't fire (the tool result carries the interruption instead), and Esc also cancels hooks that are already running.
- **Ending the session** doesn't help as a last resort. `Stop` doesn't run after a user interrupt. `SessionEnd` is meant for cleanup, but the docs don't say it fires on a crash or a killed terminal, and its default timeout is 1.5 s.

**Hook output and input**

- **Talking to Claude from a post-tool hook:** `PostToolUse` and `PostToolUseFailure` both accept JSON `hookSpecificOutput.additionalContext`, which is added to Claude's context next to the tool result (or the error). Plain stdout from these hooks does *not* reach Claude, and stderr from a hook that exits 0 is never shown. `sync.py` therefore prints JSON and always exits 0.
- **Matching a sync to its own post-tool event:** `PreToolUse` input includes `tool_use_id`, and both post-tool events carry it in their documented examples. `sync.py` records the id, so another call's post-tool event doesn't relock a sync that's still running.

**Parallel tool calls**

- **Hooks run concurrently.** For one event, all matching hooks run in parallel, so `pretooluse.py` and `sync.py` race on the same Bash call. `sync.py` only unlocks for a lone git sync, which `pretooluse.py` doesn't deny. `PostToolUse` also fires concurrently when Claude makes parallel tool calls.
- **The docs don't say how a batch is ordered.** They don't say whether every `PreToolUse` in a batch runs before any of the tools, or whether parallel Bash calls run at the same time. That leaves a race, recorded as a backlog item in **#54** and in a comment in `guardrails/sync.py`. We've chosen not to build around it yet.

## Working with it as an agent

- To bring `main` into a session: `git fetch origin main`, then run `git merge --ff-only origin/main` (or `git checkout`/`git switch`/`git reset --hard`/`git rebase` to a fetched ref) **as a command on its own**. Anything chained with `&&`, `;` or a pipe, any pathspec or `--`, and `git pull` don't trigger the unlock.
- Don't run `guardrails/sync.py` yourself: `pretooluse.py` refuses it, because a forged hook event fed to it would lift the lock.
- If a sync warning appears in your context, stop and tell the user; don't work around it.
