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

---

## Milestone 1: a parser that says *why*

**Goal:** turn worklist text into an immutable model (`Worklist`, `Robot`, `Pallet`, `Order`) and reject bad input with errors precise enough to test against.

**Design choices:**

- **Two phases, two error families.** Phase 1 reads the text: truncation, blank lines inside the worklist, non-integers, wrong field counts, leftover content. Phase 2 checks the warehouse rules: robots exist, everything is on the grid, pallets start outside the zone rows, nothing overlaps, every SKU referenced is defined and stocked. Every error is its own class with a stable code, a line and a column, rendered like a compiler diagnostic with the bad token underlined. Tests assert the exact class and location, which is what the one-fault fixtures were built for.
- **No grammar library.** The format is count-prefixed ("read N, then N lines"), which context-free grammar tools handle awkwardly. A short recursive-descent reader over a line cursor is clearer, and it records each entity's source line for the validation phase.
- **Leniency decided on purpose, not by accident.** Accepted: CRLF, extra whitespace, blank lines before the first line or after the last, a missing final newline (`BIG_ORDER.txt` has none). Rejected: signs, decimals, the `#` annotations from the spec's format description (which aren't real syntax), and blank lines *inside* the worklist. Those get their own error, `BlankLine`, because a blank line there is ambiguous: it may mean a line was deleted by accident. Error line numbers are always the file's real ones; skipping blank lines at either end never renumbers anything.
- **Integers before field counts.** A line like `# robots` reports "not an integer", not "wrong number of fields". The first draft got this backwards, and a test caught it.
- **One rule we added.** An order for a SKU that's defined but has no pallet can never be fulfilled, so it's a validation error (`NoPalletForSku`), not something a solver discovers hours later.

**Testing:**

- *Spec conformance:* `BIG_ORDER.txt` must match every number the spec promises: 5 robots, 100 SKUs, 240 pallets split 5×1 / 50×2 / 45×3, capacities 80–300, orders of 30–100 items.
- *Fixtures:* each invalid fixture must fail with the error type and line its README documents, and adding a fixture without an expectation fails the suite.
- *Round trip:* `dump_worklist(parse(BIG_ORDER))` reproduces the file byte for byte (plus a final newline).
- *Properties (Hypothesis):* random valid warehouses round-trip, and single-fault mutations (a robot pushed off the grid, a pallet moved into a zone row, an undefined SKU appended to an order, two robots stacked, truncation anywhere) each produce exactly the expected error on exactly the expected line.
- *Mutation check:* disabling the zone, collision or no-robots rule turns tests red.

**Review found a hole in "immutable".** The model is made of frozen dataclasses, but `frozen=True` only freezes the *fields*. The cached views (`pallets_by_sku`, `total_demand`, `Order.demand`) returned plain `dict` and `Counter` objects, shared by every caller, and an interpreter session showed that `wl.pallets_by_sku[0] = ()` silently changed a supposedly frozen worklist. In a solver, that kind of bug corrupts state far from where it happens. The caches now return read-only `MappingProxyType` views, a test asserts that writes raise, and CLAUDE.md now warns future agents that freezing is shallow.

**A finding about the input itself.** The spec says total demand for *each* SKU "comfortably exceeds what one pallet holds". In the real data, **13 of 100 SKUs need less than one pallet's worth in total**, so they never need replenishing. At the other extreme, SKU 0 alone accounts for 7,824 of the 64,506 units ordered, about 37 pallets' worth. Replenishment is a high-runner problem, which matters for the solver. A test pins these numbers, so the solver can rely on them.

---

## Interlude: keeping dead code out

**Prompt:** parsers tend to collect error types nobody raises anymore. Could we make that impossible here?

**The interesting part is that no single tool can.** Branch coverage can't see an unused exception class: its body runs at import, so it always looks covered. vulture can't either, because a class referenced anywhere (even only by its own test) isn't "unused" to it. So we use three checks, each covering the others' blind spots:

1. **`tests/test_error_registry.py`** reads the code's AST and requires every concrete `WorklistError` subclass to be raised in `src/` *and* asserted in a test. We proved it works by planting a `DeadError`; both checks failed.
2. **Branch coverage** (`pytest --cov`, `fail_under = 95`) catches code no test runs.
3. **vulture** at 60% confidence, scanning only `src/` and `guardrails/` (not tests, so code used only by its own test still gets flagged). The five things it flagged were all false positives, now in a small allowlist where each entry names its real user. A planted dead function got flagged.

**What the tools found on day one** was more useful than the policy itself:

- *Two dead branches in code we'd just written.* `_Source.error()` handled "this line doesn't exist", but nothing ever calls it that way (end-of-file errors are built separately), so we simplified it. The CLI's `if args.command == "parse"` could never be false, because argparse requires a subcommand. We replaced it with argparse's `set_defaults(func=...)` dispatch, which also makes room for future `simulate` and `viz` commands.
- *Real test gaps in the guardrails.* The PR check's GitHub API pagination and its `main()` were never exercised (43% covered), nor were the lock's fallbacks for machines without `chattr` (macOS). Those tests now use fakes for the network and the missing binaries.
- *Untested edge cases in the Bash hook:* commands that start or end with a separator (`; rm …`, `ls;`), and a lone `sudo`. They're now in the block and allow lists.
- *A process gap.* CLAUDE.md told agents to run ruff, but CI never did. Now it does.

Branch coverage went from 89% to 100%. We set the threshold at 95%, not 100%. It's a floor that catches regressions, not a target that rewards writing tests just to touch lines; the solver's heuristics will have branches worth judging case by case.

**What we'd do next: one check that answers the real question.** All three checks approximate the question that matters: *can running code actually raise this error?* The registry test only proves that a reference like `errors.X` exists somewhere in `src/`, and that reference could sit in an unreachable branch. Answered directly, the question needs one tool, not three. The most promising route is dynamic. Python 3.12's `sys.monitoring` can report every exception raised while code runs, so a small pytest plugin could record each `WorklistError` subclass raised during the full test run and fail if any concrete class never appears. That collapses "raised in src" and "asserted in a test" into the stronger "actually raised by a test". The static alternative, reachability from entry points over a call graph, is harder to make sound in Python: dynamic dispatch, `getattr`, and our own habit of passing error classes into `_Source.error(...)` all defeat naive call graphs. We stopped here because three cheap checks already cover the take-home. In a larger codebase with many contributors (or many agents, who like to generate speculative error classes "for completeness"), the dynamic check is the one we'd build first.

**A lesson from review: suppressing a linter is a decision, not a fix.** While adding these checks, I appended tests to existing files with their imports mid-file and silenced ruff's E402 with `# noqa`. An earlier PR had done the same, using a `pytest.importorskip` that no longer made sense once Hypothesis became a required dev dependency: it would have quietly skipped six tests instead of failing. sinback caught it in review. The fix went into each original commit (rebase in private), and the policy is now enforced, not just written down. CLAUDE.md says imports go at the top unless there's a written reason, ruff's `PLC0415` flags imports hidden inside functions, and `tests/test_lint_policy.py` fails on any `noqa` for either rule without a same-line `# justification:`. It's a small instance of this repo's recurring theme: a rule that lives only in prose is a rule an agent can rationalize its way around.


---

## Milestone 2: the referee's own rulebook

**A discovery worth more than a visualizer.** We went to the official testbench to see whether its visualizer could save us building one. The spec says it validates "entirely in the browser", and that turned out to mean what it says: the rules live in a few pure JavaScript functions in the page's public bundle. We fetched the page and its scripts once (plain GETs, nothing near the submit endpoint) and read the engine. That's a far better source of truth than the prose spec.

**Vendored, verbatim and readable.** `vendor/ti-testbench/original.mjs` holds the exact minified slices, with a provenance header (deployment ID, bundle SHA-256, character offsets) and a test that re-hashes them, so the "original" can't drift. Next to it, `testbench.mjs` is a hand-written readable port with real names and comments. A port of minified code is only trustworthy if it's proven equivalent, so the tests run both engines on thousands of fuzzed worklists and solution files, and on 400 random multi-robot warehouses timestep by timestep, and require identical results, error messages included.

**Mutation testing kept the equivalence test honest.** Planting bugs in the port showed the first version of the random generator was too naive: it proposed actions blindly, so robots almost never managed to dock a pallet and drag it around, and "apply moves before picks" went unnoticed. The generator now reads the current state and proposes plausible actions, and a test requires that over 200 accepted timesteps actually drag a docked pallet. One planted change still passes, correctly: swapping the pick and dock phases can't change anything, because they touch disjoint state.

**What the referee does that the spec doesn't say,** all pinned by tests that run against both engines: comments allowed in solution files, actions validated against the start-of-timestep state and applied in a fixed order (undock, pick, dock, move, fulfill, then refill), unlimited robot storage, trains of robots allowed, and a score equal to the timestep of the last fulfillment plus one. The full list is in `vendor/ti-testbench/README.md`.

**Three validator gaps, confirmed and reported.** The validator accepts head-on swaps (robots passing through each other), two dragged pallets landing in the same empty cell, and a robot landing where another robot's dragged pallet lands. The README forbids all three. We'll report them to Tutor Intelligence with our submission, and our initial submission won't rely on them: "Play fair." Our own simulator will reject them, while still allowing trains, which match how real robots behave.

**Watching for upstream changes without letting them block us.** Tutor Intelligence can redeploy the testbench at any time, and a vendored copy that silently drifts from the real referee would be worse than none. `verify_original.mjs` re-checks the live site against the provenance recorded in `original.mjs`'s header. It runs in its own daily workflow, deliberately *not* on pull requests and *not* a required check: if the upstream site changes, we want to hear about it (a red run and an issue with the details) without that blocking unrelated merges. Two GETs a day keeps it well within "Don't spam".

**A lesson about stacking.** Pinning `original.mjs` needed a PR stacked on the vendoring PR, plus one commit from sinback (only a human can edit the pin list). Then the vendoring PR got one more review fix, applied by amending its commit, as our rebase-in-private rule says. That stranded the stacked PR on the *old* commit: GitHub's "Files changed" tab showed the whole vendoring PR again, and merging it would have put a stale duplicate of that commit into `main`. We couldn't rebase it either, because rewriting someone else's commit is off limits. The fix was a fresh PR from `main`, with sinback re-adding the one-line pin. The rules now say a branch stops being private once someone else builds on it, and guardrail-update PRs (the only places the user writes code here) are never stacked.

---

## Interlude: pallets that advertise

**Prompt:** the instructions suggest we "consider which robots are closest to which pallets." sinback remembered two ideas from games: **The Sims' smart objects**, where a toilet *advertises* "Bladder +40" and Sims just score the ads, and **ECS** (entity-component-system, as in Bevy), where entities are ids, components are plain data and systems are per-tick loops. Games ideas often carry over well to robotics and logistics, so we sketched how they'd answer the closeness question, at a scale beyond five robots. The full note is [`docs/design/advertisements.md`](docs/design/advertisements.md).

**The two ideas work at different levels, which is why they fit together.** Smart objects decide *who holds the knowledge*. ECS decides *how state and per-tick logic are laid out*. An advertisement is just a component, and "score the ads" is just a system.

**Numbers first, because they changed the question.** One action per robot per timestep means 64,506 picks plus 1,000 fulfills can't take fewer than ⌈65,506 / 5⌉ = **13,102 timesteps**, even with zero travel. So the real cost isn't distance but *idle ticks*, and "closest" should mean "keep every robot picking on nearly every tick". That points toward bringing pallets to the robots, not optimizing robots' walks.

**The shape of the design:**

- *Advertisements are distance fields.* A multi-source BFS per SKU over the live grid lets any robot read "steps to the nearest SKU k" in O(1). Pallets broadcast, robots read, and adding a robot costs nothing. An empty pallet switches to advertising "refill me".
- *Mobile shelves.* The vendored referee showed a robot can pick from a pallet docked to *another* robot, and one tick at `y=39` refills all four of a robot's docked pallets. So a robot carrying four high-runner pallets becomes a moving advertiser, and pickers cluster around it.
- *A market, not per-robot logic.* Tasks bid for idle robots each tick, solved as an exact assignment. That's the contract-net/auction family from multi-robot task allocation: the games idea has a robotics counterpart.
- *It repeats at larger scales.* Across warehouses, each site advertises aggregate stock and ETA, and orders bid for sites the way tasks bid for robots.

**Checking a number we'd already written down.** The note first said "13 SKUs never need a refill", quoting milestone 1's entry. Re-deriving it with the parser showed that 13 is the count of SKUs needing less than *one* pallet. Counting every pallet of each SKU, **56 of 100 SKUs never need a refill at all**: their starting stock covers all demand. Replenishment is a problem for under half the SKUs, dominated by a few high runners. That's a reminder to re-derive figures rather than quote them, even our own.

**A guardrail surprise along the way.** Branching from the latest `main` silently left `.github/protected-files.sha256` at its *old* contents in this sandbox. The session's lock hook had made the old file immutable, so `git checkout` couldn't replace it, and `test_manifest_pins_the_vendored_testbench_original` went red locally. That's the checksum layer catching a stale working copy, as designed. The committed manifest was fine. We staged files by name so the stale copy couldn't sneak into a commit, verified the branch in a clean checkout, and left the lock alone: unlocking is the user's call.

---

## Milestone 5 (early): two naive solutions, and an idea the referee vetoed

**Why now.** The simulator (milestone 3) was still in review and we had nothing to submit. A valid score on the board matters more than the order of our milestones, so we built the naive baseline first, outside the quality gates, in [`naive/`](naive/README.md). The careful work resumes after it.

**Why milestone 4 (the ASCII visualizer) was skipped, then dropped.** It was skipped at first for the same reason as the rest: it wasn't needed to get a valid score. Then sinback uploaded the 172,541-timestep file to the official testbench, which stepped through it without trouble, so a viewer of our own would only duplicate that one. The deeper reason is about evidence. sinback has watched capable agents draw an ASCII picture of their own output, look at it, and call the work correct. A rendering the solver's author wrote is not a judge. Here we have a real one: the referee accepts a solution at a score or it doesn't. And when a timestep is rejected, the simulator already names the rule, the timestep and the robot, and its state can be queried directly, which is exact where a picture has to be read by eye. So the rule from here is: look however is convenient, but believe only the referee. `MILESTONES.md` marks milestone 4 as dropped.

**The idea that didn't survive the rules.** sinback's first plan was charmingly lazy: robot storage is unlimited, so let one robot pick *everything*, drive to the top row, and fulfill all 1,000 orders in the last thousand timesteps. Reading the referee settled it: `fulfill` succeeds only when the robot's whole storage equals one order exactly, and then empties it. A two-order toy worklist confirmed it (`error M: robot storage doesn't match any order`). Unlimited storage is worth exactly one order.

**What survived was the shape of the idea:** do all the hauling up front, then finish the orders without leaving the fulfillment row. That became style B.

**Style A, the milk run (299,257).** One robot, orders in file order, nearest needed pallet first, fulfill, repeat. The instructions suggest starting with "no docking", but the data rules that out: 44 SKUs have more demand than starting stock. So the robot refills by the simplest rule we could think of: the moment a pallet is emptied, drag it to the bottom row and put it back. No pallet is ever found empty, so nothing needs planning.

**Style B, the supermarket (172,541).** The robot first drags one pallet of every SKU into a shelf on rows 0 and 2, then walks row 1 between them: one sweep per order, one step up into a gap to fulfill. The layout came from one constraint: a docked pallet keeps its offset from the robot, and a rack pallet can only be docked from the aisle, so it always hangs off the robot's left or right. Every shelf cell therefore needs a free cell beside it at the moment it's filled. Row 2 fills from both ends toward a 2-wide exit, row 0 leaves every third cell empty (those gaps double as the fulfill spots), and that gives 98 cells for 100 SKUs. The two rarest SKUs sit just below the exit.

**Two bugs the first run found.** (1) Robot 1 starts exactly where pallet 77 has to be pulled out of its rack, so the "idle robots are just walls" shortcut failed; now the four idle robots are parked against the right wall first (156 timesteps). (2) A shelf pallet can hold fewer items than one order wants, so picking now loops: take what's there, refill, take the rest.

**Checked three ways.** The vendored referee accepts both files, the stricter simulator from the open simulator PR agrees on both scores, and sinback's upload to the real testbench showed 172,541 for style B, the score now on the leaderboard. The solution files themselves aren't committed: nobody can review hundreds of thousands of robot moves. A test regenerates style B on every run and checks that it's byte for byte the file that was submitted, and that the referee still gives it the same score. Neither solution uses the validator gaps: only one robot moves at a time.

**What the numbers say about the real solver.** In style B, 64,506 timesteps are picks and about 68,000 are one robot walking a 60-cell lane; refills are 30,834. One robot can't go below roughly 65,500. Everything worth having from here comes from the other four robots working in parallel, which is the next phase.
