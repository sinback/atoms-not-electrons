This project is a take-home evaluation assigned to the user (sinback) by a potential employer, Tutor Intelligence. Our job is to solve the problem described in the PROJECT_INSTRUCTIONS.md.

## Protected files

These files are the problem statement, its input, and the referee's own code. They must never change:

- `PROJECT_INSTRUCTIONS.md`
- `worklists/BIG_ORDER.txt`
- `vendor/ti-testbench/original.mjs` (the official testbench's code, copied verbatim; see that directory's README)
- `.github/protected-files.sha256` (the manifest that pins the files above by SHA-256)

Read them as much as you like. Never edit, move, delete, chmod or unlock them, and don't look for ways around the guardrails below. If you think one of them needs to change, stop and ask the user.

Guardrails enforce this in layers (README, "Guardrails", has details): `permissions.deny` rules and a PreToolUse hook in `.claude/settings.json`, a SessionStart hook that sets `chattr +i` on the files, a pytest checksum test, and a required PR status check. If a guardrail blocks you, the block is working as intended. Report it; don't work around it.

To bring a newer `main` into a session, run `git fetch origin main`, then `git merge --ff-only origin/main` (or another checkout/switch/reset/rebase to a fetched ref) as a command on its own, not chained and not `git pull`. A hook then lets git update protected files and relocks them (`.claude/README.md`). If it warns you afterwards, tell the user.

### Editing the guardrails themselves

`guardrails/pretooluse.py` runs before every Edit/Write and fails closed: if it crashes, all file edits are blocked. So when you change anything in `guardrails/`:

1. Make the change in one step (a half-applied change can leave the hook unable to import).
2. Run `python3 -m pytest tests/` right away.
3. Any PR that touches `guardrails/`, `.claude/settings.json`, `.github/workflows/protected-files.yml` or `.github/CODEOWNERS` fails the `protected-files` check by design. Only the user can merge it, with a ruleset bypass. Say so in the PR description.

## Working agreements

- **Branches:** name them for what they do: `feat/...`, `fix/...`, `chore/...`, `docs/...`, `test/...`. One topic per branch and PR.
  - If a branch is poorly named (for example a session-generated name) and the user reminds you to follow this convention, rename it with `git branch -m`. If that rename succeeds, you may delete the old poorly named branch, including its remote copy once the renamed branch is pushed. Without that reminder, don't delete branches.
- **PRs:** the user reviews and merges. Never merge, and never approve, a PR yourself.
- **History: rebase in private, merge in public.** While a branch is unmerged, it's a draft, so keep its history clean and meaningful.
  - Respond to code review by **amending or rebasing**, never by stacking "fix typo in previous commit"-style commits. Use `git commit --amend` for the latest commit; for an older one, use `git commit --fixup=<sha>` then `GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash origin/main` (non-interactive, which works for agents).
  - Then update the branch with `git push --force-with-lease`. Never use plain `--force`.
  - Each commit should stand on its own: tests pass, and the message says what it did and why.
  - Never rewrite public history: `main`, anything already merged, or a branch someone else is working on.
  - A branch stops being private the moment someone else builds on it. If a PR stacked on yours contains another person's commit, don't rewrite yours anymore: address review with new commits, or wait until the stacked PR has merged. Otherwise the stacked branch keeps the old commits, its diff shows your whole PR again, and merging it duplicates them in `main`.
- **Never stack guardrail-update PRs; branch them from `main`.** The agent writes all the code here, except where the user must approve a guardrail change themselves, for example by committing a new pin to `.github/protected-files.sha256`, which agents can't edit. Those PRs carry the user's commits, so they must never depend on a branch that might still be rewritten.
- **The vendored testbench** (`vendor/ti-testbench/`) is the referee's own code, our ground truth for the rules:
  - Never edit `original.mjs`. It's the verbatim third-party code, protected like the problem statement (see "Protected files"). If upstream drift means it must be re-vendored, stop and ask the user: only they can update its pin.
  - `testbench.mjs` must stay behaviorally identical to it (`node --test vendor/ti-testbench/*.test.mjs` proves this). Don't "fix" its known gaps there; they're documented in that directory's README, and our own simulator handles them strictly instead.
  - Our initial submission won't rely on the gaps: we report them instead, in the spirit of the instructions' closing line, "Play fair." Don't build a solution that depends on them unless the user decides otherwise.
  - If an "Upstream testbench changed" issue is open, our vendored copy may no longer match the referee: tell the user before relying on the reference validator.
  - Don't send anything to the testbench's server yourself; submitting is the user's call. Score locally instead: `node vendor/ti-testbench/cli.mjs`.
- **Invalid worklist fixtures** (`worklists/invalid/`): consult the user before adding or changing one. Each must break exactly one rule (see that directory's README).
- **Checks** (CI runs all of these; run them before pushing):
  - `ruff check . && ruff format --check .`
  - `python3 -m pytest --cov`: tests plus branch coverage, which fails below the `fail_under` in pyproject.toml
  - `vulture`: dead code in `src/` and `guardrails/`. If it flags something that really is used, add it to `vulture_allowlist.py` with a comment naming the user, or delete the code.
- **No dead error types:** every concrete `WorklistError` must be raised in `src/` and asserted in a test (`tests/test_error_registry.py` enforces this). When you add an error class, add the code that raises it and a test for it in the same commit.
- **`frozen=True` is shallow.** A frozen dataclass stops you reassigning its fields, but a field (or `cached_property`) that holds a `list`, `dict`, `set` or `Counter` can still be mutated in place by anyone holding a reference, and a cached value is shared by every caller. In a model that's meant to be immutable:
  - store sequences as `tuple`s, and return mappings as read-only `types.MappingProxyType` views (callers who need `Counter` methods can wrap the value with `Counter(...)`)
  - don't return a mutable object from a `cached_property` on a frozen class
  - test it: assert that writing to the value raises `TypeError` (see `tests/test_parser.py`, "immutability")
- **Imports go at the top of the module.** Don't silence E402 (import not at top) or PLC0415 (import inside a function) to make a misplaced import pass lint. Move the import. The only exception is a coherent, written justification, such as:
  - a deliberately lazy import, for performance (a heavy module only one rarely used path needs) or availability (an optional dependency that may not be installed)
  - an import that must follow setup code, like the `sys.path` bootstrap that lets `guardrails/*.py` run as hook scripts (ruff already allows that pattern without a `noqa`)

  Write the reason on the same line: `# noqa: E402  # justification: <why>`. `tests/test_lint_policy.py` fails on any unjustified `noqa` for these rules. "The test needed it" or "it was quicker" doesn't count.
- **Review map** (`.github/review-map.toml`): says which changed files to read closely, which to check through an artifact, and which are generated. Follow it, and when you add or move a file it lists, update the map (`.github/scripts/test_review_map.py` fails on a stale glob).
  - **Files in the `read-closely` tier get more comments, not fewer.** Reviewers are meant to read them to learn. Treat each one as a classroom for the concept it covers (for a test file, for example: "treat this file as a classroom for differential testing"). Write an explanation of each fixture, helper and test for the benefit of a junior engineer who may not be a pytest wizard yet: what it is, why it exists, and what would go wrong without it. A docstring that only restates the name doesn't count.
  - Files in the other tiers keep the usual terse style: generated ones are never hand-edited, and `verify-via` ones are checked through their artifact.
- **STORYTELLING.md:** after each milestone (or a notable lesson), add an entry. Evaluators read it to follow our reasoning.
