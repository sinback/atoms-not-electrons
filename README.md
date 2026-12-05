# atoms not electrons 🤖📦

A planner for a fleet of warehouse robots, written for [Tutor Intelligence](https://tutorintelligence.com)'s take-home challenge. Five robots on a 60×40 grid must fulfill 1,000 orders as fast as possible, picking items from pallets, delivering orders at the top row, and dragging empty pallets to the bottom row to refill. The score is the total number of timesteps. The full problem statement is [`PROJECT_INSTRUCTIONS.md`](PROJECT_INSTRUCTIONS.md).

> **Status:** Milestones 0 (repository guardrails), 1 (worklist parser), 2 (vendored referee) and 3 (simulator) are done. See [`MILESTONES.md`](MILESTONES.md), and [`STORYTELLING.md`](STORYTELLING.md) for the reasoning behind each step.

## Layout

| Path | What |
|---|---|
| `PROJECT_INSTRUCTIONS.md` | The challenge, verbatim. **Protected.** |
| `worklists/BIG_ORDER.txt` | The input we're solving. **Protected.** |
| `worklists/invalid/` | Single-fault malformed worklists for parser tests (see its README) |
| `src/warehouse/` | The planner package: domain model, worklist parser, CLI |
| `src/warehouse/sim/` | Our simulator: live state laid out as ECS (entity-component-system, a data-layout pattern from game development: entities are plain IDs, components are arrays of data, systems are functions over them), the rules (the referee's, plus stricter collision rules), and solution files |
| `docs/design/` | Design notes for the solver, written before the code |
| `vendor/ti-testbench/` | The official testbench's rules engine (verbatim, plus a readable port proven equivalent), used as our reference validator. Its README documents the rules as the referee enforces them. The verbatim `original.mjs` is **Protected**. |
| `guardrails/` | Stdlib-only code that keeps the protected files intact |
| `tests/` | pytest suite, including Hypothesis property tests |

## Usage

```bash
PYTHONPATH=src python3 -m warehouse parse worklists/BIG_ORDER.txt
```

A valid worklist prints a summary. An invalid one prints a compiler-style diagnostic and exits 1:

```
worklists/invalid/1.txt:2:1: error[out-of-bounds]: robot 0 starts at (1000, 1000), outside the 60x40 grid
  |
2 | 1000 1000
  | ^^^^ x must be in 0..59
```

The parser runs in two phases with separate error families: **syntax** (`WorklistSyntaxError`: truncation, blank lines inside the worklist, non-integers, wrong field counts, leftover content) and **validation** (`WorklistValidationError`: no robots, off-grid positions, pallets in a zone row, collisions, undefined or unstocked SKUs). Each error carries its exact line and column, so tests can assert *why* a worklist failed, not just *that* it failed.

### Simulating a solution

<!-- TODO: a later PR turns off the no-swaps rule; when it lands, update this wording. -->
Our own simulator scores a solution the way the referee does, but stricter where the instructions are: by default it also rejects head-on swaps and two entities landing in one cell, which the referee misses (see `vendor/ti-testbench/README.md`, "Validator gaps"). Trains of robots are allowed, and `--allow-swaps` accepts swaps between two robots, as the referee does.

```bash
PYTHONPATH=src python3 -m warehouse simulate solution.txt   # against worklists/BIG_ORDER.txt
```

Violations name our rule and the referee's matching error code, e.g. `error[move-not-adjacent] … (testbench: error B)`. It's fast enough for solvers to step and copy in their search loops; `scripts/bench_sim.py` measures it on your hardware.

**Known divergences from the referee.** Everything else matches exactly, as `tests/test_sim_differential.py` checks on every run.
- `SWAP`: by default we reject head-on swaps, two entities passing through each other. The referee accepts them. With `--allow-swaps` (`allow_swaps=True` in code), we accept a swap between two robots, as the referee does; a swap that involves a pallet is still rejected. <!-- TODO: a later PR turns off the no-swaps rule; when it lands, update this wording. -->
- `SHARED_LANDING`: we reject two entities ending a timestep in the same cell, whether a robot and another robot's dragged pallet, or two dragged pallets. The referee accepts both, and two pallets in one cell then corrupt its pallet lookup (`vendor/ti-testbench/README.md`, "Validator gaps").
- `ENTER_LOST_PALLET`: the referee can lose track of a dragged pallet that enters a cell as another robot's dragged pallet leaves it on a later line of the file (`docs/notes/referee-loses-a-pallet.md`). We track the same lost pallets, so a later action on one fails here with the referee's own error code. We also reject moving a robot or dragged pallet onto a lost pallet, which the referee can't see and so allows.
- `FULFILL_ORDER_TAKEN`: we reject a timestep where more robots fulfill identical orders than such orders remain. The referee accepts it, and the extra fulfills silently do nothing (`vendor/ti-testbench/README.md`, "Robots and orders").
- Solution files: our integers are strict, so `12abc` is an error. The referee reads it as 12.
- Worklists (our parser, `src/warehouse/parser.py`): we reject blank lines inside the worklist, pallets starting on a zone row, and orders for SKUs no pallet holds. The referee accepts all three — possibly because none of these cases matter in the case of BIG_ORDER.txt.
- The referee's error S (4 docked pallets) has no counterpart in our rules, because it can never fire (`vendor/ti-testbench/README.md`, "Movement and docking").

All of the strict-only cases are pinned against the referee in `tests/test_sim_differential.py`.

### Scoring a solution with the referee's own code

The official testbench validates in the browser, so we vendored its rules engine and can score any solution file the same way it would, without contacting their server (Node 20+, no npm dependencies):

```bash
node vendor/ti-testbench/cli.mjs solution.txt   # prints {completed, score, error, ...}
```

## Development

```bash
python3 -m pip install pytest hypothesis pytest-cov vulture ruff   # Python 3.12+
ruff check . && ruff format --check .   # lint and format
python3 -m pytest --cov                 # tests + branch coverage (fails under the pyproject threshold)
vulture                                 # dead code; justified exceptions live in vulture_allowlist.py
```

Three checks keep dead code out, because each catches what the others can't:

| Check | Catches | Can't catch |
|---|---|---|
| Branch coverage | Lines and branches no test runs | An unused exception class (its body runs at import, so it looks covered) |
| vulture | Functions, classes and attributes nothing references | A class referenced somewhere but never actually raised |
| `tests/test_error_registry.py` | An error type that's never raised in `src/`, or never asserted in a test | Anything outside the error types |

## Guardrails

AI agents do much of the work in this repo, so the problem statement and its input are protected against accidental (or overeager) edits. Each layer catches what the one before it can miss:

| # | Layer | Where | What it stops |
|---|---|---|---|
| 1 | Instructions | `CLAUDE.md` | Well-behaved agents, who are told what's protected and why |
| 2 | Permission rules + PreToolUse hook | `.claude/settings.json`, `guardrails/pretooluse.py` | Edit/Write/NotebookEdit on protected paths (checked exactly, after resolving symlinks), plus Bash commands that would write them: redirects, `sed -i`, `rm -r` on a parent directory, globs, `bash -c '...'`, and more. Blocked calls tell the agent why. File tools fail closed if the hook crashes. |
| 3 | Immutable files | `guardrails/lock.py` (SessionStart hook) | Anything that gets past layer 2, like a script opening the file itself. Uses `chattr +i`, because cloud sessions run as **root**, which ignores `chmod`; falls back to `chmod a-w` elsewhere. |
| 4 | Checksum test | `.github/protected-files.sha256`, `tests/test_protected_files.py`, `ci.yml` | Any change at all, caught locally and in CI |
| 5 | Required PR check | `.github/workflows/protected-files.yml`, `guardrails/pr_check.py` | **Merging.** Fails any PR that modifies, deletes or renames a protected file, or touches the guardrails themselves. |

Layer 5 runs on `pull_request_target`, so GitHub runs the workflow and script **from the base branch**. A PR can't disable the check by editing it. The job never checks out or runs PR code; it only asks the API which paths changed.

The manifest `.github/protected-files.sha256` is the single source of truth: every layer reads the protected-file list from it, and `sha256sum --check` understands it directly.

### One-time GitHub setup (repo admin)

A workflow alone can't block a merge; a **ruleset** has to require it. In **Settings → Rules → Rulesets → New branch ruleset**:

1. **Target:** the default branch (`main`). **Enforcement:** Active.
2. **Bypass list:** add *Repository admin*, set to *For pull requests only*. This is the deliberate override for PRs that legitimately change the guardrails.
3. Enable **Restrict deletions** and **Block force pushes**.
4. Enable **Require a pull request before merging** (0 approvals is fine for a solo repo). This stops direct pushes from skipping the checks.
5. Enable **Require status checks to pass** and add `protected-files` and `tests`.

6. **Allow `pull_request_target` (public repos only).** From **2 Dec 2026**, GitHub blocks `pull_request_target` by default on public repositories that have no Actions event policy. Without a policy, `protected-files` would stop running and the required check could never pass. In **Settings → Actions → Policies**, create a policy: *Enforcement* Active, *Target workflows* only `protected-files` (so `ci` is untouched), and under **Restrict events** an allowlist of just `pull_request_target`, the only event that workflow uses. If someone later adds another trigger to `protected-files.yml`, update the policy too, or the new trigger will be blocked. (A policy targeting all workflows would need `push` and `pull_request` allowed as well, or `ci` would break.) Until then the warning is "evaluate mode" and runs continue; policy insights show what would be blocked. Docs: <https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target>.

`protected-files` only starts running once its workflow is on `main` (a `pull_request_target` property), so it first appears on the PR *after* the one that adds it.

### Changing a protected file on purpose (humans only)

Update the file, regenerate its pin (`sha256sum PROJECT_INSTRUCTIONS.md worklists/BIG_ORDER.txt`, then paste the results into the manifest), and merge with the admin bypass. In a session where the files are locked, run `python3 guardrails/lock.py --unlock` yourself first; the hook refuses to let an agent run it.
