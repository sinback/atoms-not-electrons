# Storytelling: how we got here

A running log of decisions, surprises and lessons, one entry per milestone (or notable detour). The aim is to show the reasoning, not just the result.

---

## Prelude: invalid fixtures that failed for the wrong reasons

Before writing a parser, sinback hand-sketched invalid worklists the parser would be tested against. Three of the four they started with accidentally broke **more than one** rule, running afoul of the one-fault rule we developed after the fact. For example, `NO_ROBOTS.txt` was also missing its `num_pallets` line and referenced an undefined SKU. A negative test that only asserts "raises an error" would have passed whichever fault the parser tripped on first, so it would prove very little.

**Fix:** every fixture now differs from a known-valid worklist in exactly one way, verified with `diff`. Fixtures are numbered, and a README table records each one's fault, line and expected error. Parser tests will assert the specific error *type and line*.

**Lesson:** test fixtures are code too, and a test is only as precise as its input. The worklist file format is fairly unfriendly to human authors thanks to its lack of English annotation, so care should be taken by both humans and agents when writing them. `diff` can help a lot; humans are advised to have a scratchpad reminding them of the file format if needed.

---

## Milestone 0: protecting the problem statement from our own agents

**Goal:** make sure no agent can modify `PROJECT_INSTRUCTIONS.md` or `BIG_ORDER.txt`, whether by accident, by "helpfully" fixing a typo, or by rewriting the input to make a solver look good.

**Approach:** defense in depth, with each layer covering a gap in the one before (full table in the README). A few findings shaped the design:

- **`chmod -w` does nothing here.** The cloud sandbox runs as root, and root ignores permission bits. We tested it, and an append went straight through. `chattr +i` (the immutable flag) *does* stop root, which we also tested. It's still only a speed bump, since root can clear the flag, so the hook refuses `chattr -i` and the real enforcement lives on GitHub.
- **Read the docs, not your memory.** We'd planned `Write(path)` deny rules. The Claude Code docs say file-path rules are matched only through `Edit(path)`, which covers every file-writing tool, and that a leading `/` anchors at the project root, not the filesystem root. Two quiet bugs avoided.
- **A workflow isn't a gate.** A failing GitHub Action doesn't block merging until a ruleset marks it *required*. And a normal `pull_request` workflow can be disabled by the very PR it checks, since that PR runs its own edited copy. Using `pull_request_target` runs the base branch's copy instead. It's safe here because the job never executes PR code.
- **One source of truth.** The protected-file list lives only in the SHA-256 manifest. The hooks, the test and the PR check all read it, so the layers can't drift apart.

**The guardrail's first catch was its author.** While verifying the hook, it blocked one of *my* commands: a multi-line `python3 -c "..."` that merely *read* `BIG_ORDER.txt`. The cause: I'd split commands into lines before tokenizing, so a quoted string spanning lines looked unbalanced, and the fail-closed fallback denied it. That bug would also have blocked any multi-line commit message mentioning the file. The fix was to tokenize whole commands with quote-aware newlines and skip heredoc bodies. Both cases are now regression tests.

**…and then it locked its author out.** Mid-fix, an edit added code that used `re` before the matching `import re` edit landed. The hook crashed on load, and because file tools are configured to fail closed (`onFailure: "block"`), every Edit and Write in the session was refused, including the fix. Bash is deliberately *not* fail-closed for exactly this reason, so we repaired the file there. The lesson went into `CLAUDE.md`: change guardrail code in one step and run the tests immediately.

**…and on resume, it tripped over its own lock.** When the session resumed, the SessionStart hook reported `chmod failed` for every file. The files were still immutable from the first run, and the immutable flag blocks `chmod` too, even for root. The files stayed protected, but a guardrail that cries wolf trains everyone to ignore it. `lock()` now checks `lsattr` first and reports "already locked". We wrote the regression test first and watched it fail before fixing the code.

**Verification:** 93 tests: exact file-tool blocks (relative paths, `..`, absolute paths, symlinks), 36 Bash commands that must be blocked and 18 that must be allowed, the PR classifier (including renames and deletions), and the lock/unlock round trip and its idempotency. A mutation check (making the hook allow everything) turns 50 of them red, so the tests have teeth.

**Two Actions warnings, two different kinds of fix.** GitHub flagged our workflows with a Node 20 deprecation and a `pull_request_target` policy notice. The Node one is a code change: `actions/checkout` and `actions/setup-python` moved to v7, and we checked each tag's `action.yml` says `node24` rather than trusting a changelog. The policy one is *not* a code change. From 2 Dec 2026, public repos without an Actions event policy get `pull_request_target` blocked by default. We could dodge it by switching to `pull_request`, but that reopens the hole layer 5 exists to close (a PR could edit the check that judges it). So the workflow stays, and the repo admin adds a policy that explicitly allows the event. That's a settings change an agent shouldn't make, so it's documented in the README setup list instead.

**Known limits, stated honestly:** the Bash check is a heuristic; an agent determined to write via `python -c "open(...)"` gets past layer 2. Layer 3 stops that in practice, and layers 4–5 make sure it can't land. GitHub can't tell the user's agent from the user when they share credentials, so the final human gate is that agents here never merge.
