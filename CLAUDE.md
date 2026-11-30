This project is a take-home evaluation assigned to the user (sinback) by a potential employer, Tutor Intelligence. Our job is to solve the problem described in the PROJECT_INSTRUCTIONS.md.

## Protected files

These files are the problem statement and its input. They must never change:

- `PROJECT_INSTRUCTIONS.md`
- `worklists/BIG_ORDER.txt`
- `.github/protected-files.sha256` (the manifest that pins the two above by SHA-256)

Read them as much as you like. Never edit, move, delete, chmod or unlock them, and don't look for ways around the guardrails below. If you think one of them needs to change, stop and ask the user.

Guardrails enforce this in layers (README, "Guardrails", has details): `permissions.deny` rules and a PreToolUse hook in `.claude/settings.json`, a SessionStart hook that sets `chattr +i` on the files, a pytest checksum test, and a required PR status check. If a guardrail blocks you, the block is working as intended. Report it; don't work around it.

### Editing the guardrails themselves

`guardrails/pretooluse.py` runs before every Edit/Write and fails closed: if it crashes, all file edits are blocked. So when you change anything in `guardrails/`:

1. Make the change in one step (a half-applied change can leave the hook unable to import).
2. Run `python3 -m pytest tests/` right away.
3. Any PR that touches `guardrails/`, `.claude/settings.json`, `.github/workflows/protected-files.yml` or `.github/CODEOWNERS` fails the `protected-files` check by design. Only the user can merge it, with a ruleset bypass. Say so in the PR description.

## Working agreements

- **Branches:** name them for what they do: `feat/...`, `fix/...`, `chore/...`, `docs/...`, `test/...`. One topic per branch and PR.
- **PRs:** the user reviews and merges. Never merge, and never approve, a PR yourself.
- **History: rebase in private, merge in public.** While a branch is unmerged, it's a draft, so keep its history clean and meaningful.
  - Respond to code review by **amending or rebasing**, never by stacking "fix typo in previous commit"-style commits. Use `git commit --amend` for the latest commit; for an older one, use `git commit --fixup=<sha>` then `GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash origin/main` (non-interactive, which works for agents).
  - Then update the branch with `git push --force-with-lease`. Never use plain `--force`.
  - Each commit should stand on its own: tests pass, and the message says what it did and why.
  - Never rewrite public history: `main`, anything already merged, or a branch someone else is working on.
- **Invalid worklist fixtures** (`worklists/invalid/`): consult the user before adding or changing one. Each must break exactly one rule (see that directory's README).
- **Tests:** `python3 -m pytest`. Lint/format: `ruff check . && ruff format --check .`
- **`frozen=True` is shallow.** A frozen dataclass stops you reassigning its fields, but a field (or `cached_property`) that holds a `list`, `dict`, `set` or `Counter` can still be mutated in place by anyone holding a reference, and a cached value is shared by every caller. In a model that's meant to be immutable:
  - store sequences as `tuple`s, and return mappings as read-only `types.MappingProxyType` views (callers who need `Counter` methods can wrap the value with `Counter(...)`)
  - don't return a mutable object from a `cached_property` on a frozen class
  - test it: assert that writing to the value raises `TypeError` (see `tests/test_parser.py`, "immutability")
- **STORYTELLING.md:** after each milestone (or a notable lesson), add an entry. Evaluators read it to follow our reasoning.
