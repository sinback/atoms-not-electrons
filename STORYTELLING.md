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

---

## Milestone 3: our own simulator, held to the instructions

**Goal:** a simulator solvers can step tick by tick and copy for lookahead, with the referee's semantics but the instructions' stricter collision rules.

**Shaped for what comes next.** The design note (docs/design/advertisements.md) describes ECS-style live state, and its distance fields and task market are milestone 6 material. The *state model*, though, is exactly what a simulator is, so we built it that way now to avoid a refactor later. Entities are plain IDs, components are parallel arrays (`World`), and each phase of the referee's step (undock, pick, dock, move, fulfill, refill) is a system. Solvers will add their own systems before `step` without touching it. A `Solution` is the whole submission; "plan" stays reserved for what solvers do.

**Same verdicts as the referee, plus strictness.** Every referee rule is ours too, checked in the referee's order and tagged with its error code (B, Z, AC, ...). Strict-only rules come last: `SWAP` (head-on passes), `SHARED_LANDING` (two entities ending in one cell) and `FULFILL_ORDER_TAKEN`. Trains are allowed, as with the real robots.

**Differential testing made the contract precise.** A Python test keeps one Node process running the verbatim referee (`vendor/ti-testbench/batch.mjs`) and plays 300 small, crowded warehouses step by step. On every proposal, either both accept with identical scores and final states; or the referee rejects and we reject at the same timestep with the same error code; or only we reject, with a strict-only rule. That's over 6,000 accepted timesteps, 22,000 rejected ones and 24 strict-only gap cases, in about 15 seconds. Planting a bug in a phase or a rule turns it red.

**Reading the referee closely found two more things.**
- Its error S ("robot already has 4 docked pallets") can never fire. Four docked pallets fill every adjacent cell, so any dock target is the robot's own pallet, which fails a different check first. We left the rule out rather than keep code no test could reach.
- Two robots fulfilling identical orders when only one remains: both pass validation, and the second silently does nothing. That's a wasted tick nobody is told about. It's our fourth strict rule.

**And one we got wrong, then caught.** We first noted that the referee skips the refill on timesteps where no robot acts. That's true of its code, but it can't change any outcome: a robot reaches the replenishment row, or a docked pallet loses stock, only through an action, and the refill runs at the end of that same tick. We corrected the docstring instead of documenting a non-issue.

**A second review, by a different agent, found a real disagreement.** Before merging, a fresh session reviewed the simulator against the referee's source instead of against its own tests. It found that the referee accepts `undock 111 19`: cells are looked up by the single number `100*y + x`, undock targets are never bounds-checked, and that target produces the same number as the real cell (11, 20). We rejected it, but labeled the rejection with a referee error code the referee doesn't raise, which is exactly what the differential contract forbids. The random generator never aims an undock off the grid, so 28,000 compared timesteps hadn't noticed. Now our lookup decodes the number the way the referee does, and the off-grid target itself is a strict rule, `UNDOCK_OFF_GRID`. The lesson: a differential test only covers the inputs its generator can imagine.

**The same review added a check for the simulator's own weak spot.** `World` stores three facts twice (where each robot and pallet is, and who has docked what), once per direction of lookup. Nothing stopped the two copies drifting apart. The differential test now asserts they agree after every accepted timestep. They did, on all of them.

**Evidence from real solutions.** The two naive solutions (299,257 and 172,541 timesteps, built separately) get identical scores from this simulator and from the referee. That exercises single-robot rules at length: long drags, refills, a thousand fulfills. It says nothing about conflicts between robots, which only the random warehouses cover.

**Is a shared landing a real bug, or only untidy?** In review, sinback asked whether the referee stops anything from *entering* a cell another entity also ends up in, since that decides whether `SHARED_LANDING` guards against a real problem. It does check entering, but only against what stands in the cell at the start of the timestep, and it compares destinations only between two robots. So we tested what an overlap leads to. Two pallets in one cell break the referee's own bookkeeping: it finds pallets through a map with one entry per cell, so the later pallet hides the earlier one. A pick there takes the wrong SKU, the hidden pallet's robot can't undock it, and once the other pallet leaves, the hidden one is a ghost that robots walk onto and nobody can pick from. A robot and a pallet in one cell corrupt nothing, because robots and pallets are looked up separately, but the overlap can be made to last: undock the pallet under the robot. Both cases stay strict-only rules, and `vendor/ti-testbench/testbench.test.mjs` pins each consequence against both engines.

**A bug another branch had already found, and a rule we got wrong first.** Asked whether gap 2 was the referee bug written up on the rings branch (`docs/notes/referee-loses-a-pallet.md`), we checked, and it wasn't: that one is a pallet *following* another out of its cell, a move the referee allows, after which its pallet lookup can lose the arriving pallet. Our simulator kept the pallet, so on the note's six-line solution the referee failed at timestep 3 and we accepted every line: a real break in the differential contract, which 28,000 random timesteps had never produced. Our first fix was a strict rule forbidding the move outright. Replaying a real solution, the lanes solver's 35,985, showed why that was wrong: the lanes solver makes this move, in the losing order, and the referee accepts the run, because the loss heals as soon as the pallet's robot moves again. So the simulator now tracks the pallets the referee has lost and gives its verdict on whatever comes next; only moving onto a lost pallet, which the referee can't see, is strict. Replaying the note's files also corrected the note: the loss depends on the order of the lines in the file, not on robot IDs. Two lessons. What the random generator can't imagine, the solvers had already met, so notes from solver work are test cases waiting to be written. And a strict rule should be checked against real solutions before it's trusted, not only against the case that inspired it.

**Reviewing tests you can't read.** sinback found `tests/test_sim_rules.py` hard to review: forty-odd scenarios written as coordinate tuples, which the eye glazes over. That's a known trap in reviewing AI-written code: reading harder doesn't verify anything. So we split the question. *Can each test fail?* A mutation sweep switched off each rule's check in turn, in throwaway copies; all 27 rules turned at least one test red, and it showed `ENTER_LOST_PALLET` is pinned only by the differential tests. *Does each scenario set up what its name claims?* That's a question for eyes, so `scripts/draw_rule_scenarios.py` now draws every scenario, one grid frame per timestep, into `docs/rules/`, where GitHub shows the pictures inline. The reviewer's attention goes where only a person can judge: whether a picture matches its name, and which rules should be strict at all.

**Speed:** fast enough for solvers to step and copy in their loops, in plain Python. We don't quote a number from the sandbox, because its hardware is unknown; `scripts/bench_sim.py` measures it on a known machine. NumPy can wait until profiling asks for it.

**The stale lock, part two.** As in the design-note PR, the session lock had frozen the protected manifest at its pre-pin contents, so this checkout couldn't advance to the latest `main`. This time we worked in a separate `git worktree` of `main` and locked *its* protected files with its own lock script before starting. A session-start lock can't follow manifest changes mid-session; that gap is filed as an issue for the user to decide on.

---

## Interlude: leaning the rows apart

**Prompt:** `fleet.analysis.lanes.measure` showed the pickers spending 23.3 moves per order just switching between the two pallet rows of their lane. Every row put its busiest SKUs in the middle, so mid-lane both rows held what nearly every order needs. The idea (issue #27): make alternate rows lean opposite ways, busiest SKUs toward the left in the three-pallet rows and toward the right in the two-pallet rows, so in each half of a lane one row does most of the work.

**We measured a dial, not a single switch.** One parameter sets how far each row's busiest point sits from the centre. Ten settings, every score confirmed by the referee: the score fell steadily from 52,986 to **45,210 (−15%)**, and row switches from 23.3 to 14.0. Keeping the four busiest SKUs central and leaning the rest did worse (49,314). The table is in `fleet/README.md`.

**The score kept improving after row switches stopped.** Row switches flattened at about 14 per order a third of the way along the dial; the rest of the gain came from less backtracking and much less waiting. The measuring tool counts waiting as "idle" but can't say what the pickers were waiting for, so we report it as unexplained rather than guess.

**Leaning all the way deadlocked the solver.** With the busiest SKUs in the very end columns, the run stopped at about timestep 9,800. Dumping the solver's state showed a swap: the runner stood on the cell a picker needed, the picker stood on the cell the runner needed, and every other picker was waiting on an empty pallet the runner could no longer reach. That's a bug in the planning, not the layout, and the runner code belonged to another agent's branch, so we documented it instead of fixing it here. The layout we kept is one column short of that cliff, and the full-run test pins its score, so a change elsewhere that tips it over will show up.

---

## Milestone 6: five robots, four lanes, and a climb from 52,986 to 35,985

This entry covers two days of work on the multi-robot solver in `fleet/`. It is long on purpose: the reasoning changed several times, and the numbers are what changed it.

### Where we started

The single-robot "supermarket" (see `naive/`) scored 172,541 and put us at #86 on the leaderboard. The board only shows a few rows around your own, and nothing at all until you have submitted. Just below us was a cliff: the next entry down needed nearly twice our timesteps. That told us the supermarket's one idea, bring the pallets to the fulfillment row once and then stay there, was the dividing line between two kinds of solution. Four of our five robots were parked, so the next step was obvious.

### The design: shared shelves

**The constraint that shaped everything was the pallet count.** Every robot must be able to reach every SKU in an order, because a robot can only fulfill when its storage matches one order exactly, and robots can't hand items to each other. The Big Order has 240 pallets for 100 SKUs: 45 SKUs with three pallets, 50 with two, 5 with one. That is far too few to give five robots a full shelf each.

**So pallets are shared between neighbours.** Five rows of pallets run across the top of the warehouse with a lane between each pair. A robot in a lane reaches the row above it and the row below it, so each row serves two lanes. Rows alternate between the three-pallet SKUs (rows 0, 2, 4) and the two-pallet SKUs (rows 1, 3). That gives exactly four lanes complete coverage and uses all 240 pallets. A fifth lane would need a third copy of the two-pallet SKUs, which doesn't exist.

**The five single-pallet SKUs stand beside the side corridors,** against the walls. Every robot passes through a corridor at the start and end of each order on its way to row 0, so a single pallet there serves all four lanes at no extra travel.

**The fifth robot is the refill runner.** Lanes are two cells wide so that it can stand below a pallet, dock it on its north side, and step back to pull it out of its row.

### How five robots avoid each other: bookings

We did not write collision avoidance. Each robot plans a short *chain* of timesteps (walk here, dock that, pick three) and books every cell it will occupy, and every cell of any pallet it drags, for each of those timesteps. A robot planning later routes around the bookings. Nothing is ever re-planned: first to book wins. A robot with no plan is assumed to stay where it is forever, and a chain may only end somewhere no later booking needs. The whole mechanism is `fleet/bookings.py`.

To stay clear of the referee's validator gaps, a robot may only enter a cell that is empty both before and after the move. That rules out swaps and tailgating by construction.

### Setup, and the re-grip that made it parallel

sinback asked whether a docked pallet can really never turn around its robot. It can't while docked, but a robot can undock, walk round, and dock from another side: four timesteps for a quarter turn. We confirmed that against the referee and wrote it down (`docs/design/docking-geometry.md`, in the naive PR), calling it an option nobody used.

**The fleet's setup is built on it.** A rack pallet can only be reached from its aisle, so it starts on the robot's east or west side. Pushing it up into a shelf slot needs it on the north side. So every pallet is pulled sideways into the aisle, re-gripped from below, carried to its slot and pushed in. Because every slot is filled from below, slots can be filled in any order, by all five robots at once. The solution file has 743 docks, and that number is exactly what this account predicts: two for each of 235 shelf pallets, one more for the 15 that were staged, one for each of the 5 wall pallets, and one for each of 253 refills. We had no visualizer; that count, from a file the referee accepted, was how we knew what the robots were doing.

**Order matters during setup,** because the lower lanes overlap the top rack block. The first version left 17 pallets stranded: slots in the lower rows had been filled before the racks standing in the lanes were emptied. Now pallets in that zone leave first. Those bound for the top three rows go straight there, and those bound for the lower two wait in a staging row in the middle cross-aisle until the zone is clear.

**A better heuristic fixed two problems at once.** The route search first used straight-line distance as its guide, and gave up on long detours: the last two pallets could never find their way into a lane from its far end. Guiding it with a true distance map (a breadth-first field spreading out from the goal) fixed that, and setup's run time fell from 260 seconds to under 3.

### What the referee caught

Every one of these was in our own booking logic, and every one was found by the referee or the strict simulator, not by reading the code:

- A pallet set down in the middle of a re-grip wasn't checked against another robot's booked path. Two robots re-gripping neighbouring pallets walked into each other's.
- The same check was missing at the moment of re-docking.
- One chain could pick twice from the same wall pallet (once for the order it was finishing, once for the next) and count the stock once. The referee stopped the run at timestep 34,716 on a pick from an empty pallet.

### 52,986, and an estimate that was wrong

The first complete run scored **52,986**, and moved us to #41. We had guessed 40,000 to 45,000. The solution file showed why: the runner, carrying one pallet per trip, made 253 trips and was busy for almost the whole run, and pickers spent 18% of all robot-time waiting.

### The runner carries three (47,765)

A robot on the bottom row refills everything docked to it, and can hold a pallet on its west, east and north sides (not south: that cell is off the grid). Every shelf pallet starts on the north side, so to collect a second one the first is re-gripped onto a side, inside the lane. The most urgent pallet is collected last and put back first, so that it is away the shortest.

**The idea took minutes. Three deadlocks took the rest.** Each only appeared when a full run stopped moving, and each needed a dump of who was waiting for what:

- A picker waiting for a pallet stood one column from its slot, exactly where the wider runner needed to stand.
- The runner, unable to put a pallet back, rested on the cell a picker was waiting to use.
- A picker stood where the runner's *side* pallet needed to pass.

The rules that came out of it: a picker with nothing it can pick moves to the far end of its lane whenever the runner has work there; the runner backs off to the open floor after a few failed tries; robots with no orders left leave their lanes. Refills went from 253 in 253 trips to 269 in 121, and the score to **47,765**. That was a 10% gain, less than hoped, and the next measurement explained why.

### Measuring instead of estimating

Our guesses about where the time went had been wrong twice, so we wrote `fleet.measure` (now `fleet.analysis.lanes.measure`). It reads only the solution file, and sorts every picker timestep into picking, moving along the lane, switching between the lane's two rows, corridor travel, backtracking, and standing idle. At 47,765, per order:

| | Timesteps per order |
|---|---|
| Picking | 64.5 |
| Crossing the lane, net | 52.0 |
| Switching rows | 23.3 |
| Idle | 14.1 |
| Corridor | 14.0 |
| Backtracking | 10.4 |

Three findings. Row switching was worse than estimated (we had said 18). The runner was no longer the bottleneck. And the net crossing, 52, is close to a hard limit for fixed shelves: a robot in a lane touches at most two pallets per step, so 95 SKUs need about 48 cells of lane, and an order's SKUs are scattered along all of it.

### An experiment: two agents, the same issues

sinback wanted to know what a cheaper agent could do with a well-specified task, so two pieces of work were written up as issues and given to another agent, on its own branch, told not to read ours.

- **The three-pallet runner (issue #26)** was implemented twice. Ours scored 47,765 with 121 trips. The other agent's scored **47,237** with 158 trips (PR #29). It carried fewer pallets per trip and still finished sooner. We haven't yet studied why; a shorter time away per pallet is the likely reason.
  - **The other agent's own measurements point the same way.** PR #29's description tries a dozen variants, every score from the referee. Batching any three urgent pallets, from any rows, cut trips to about 100 but scored 54,000 to 56,000: each refilled pallet was away from its slot for 215 to 229 timesteps instead of 110, and the pickers waited for it. The cause is the layout. A pallet can only be taken from the lane below its row, and lanes only meet at their ends, so pallets in different rows are a long walk apart: collecting three took about 98 timesteps and putting them back about 197. (Its first proximity filter used straight-line distance, which counted a pallet three rows straight up as near.) Allowing only pallets in the same row, at most 8 columns apart, cut collection to about 18 timesteps and gave the 47,237. A control run with one pallet per trip (51,763) attributes about 4,500 of the 5,749 timesteps saved to carrying several pallets, and about 1,200 to a picker rule and a threshold change made along the way. These are measurements of its implementation, not ours, so we still can't say how much of the gap between the two comes from this. That agent also saw 6, 8 and 10 columns score 48,356, 47,237 and 49,042, and concluded that differences of a few hundred timesteps between variants are probably noise. Its code was not carried forward (`feat/runner-multi-carry` isn't in the later branches' history), so the PR's description is where the full table lives.
- **The row layout (issue #27)** went only to the other agent. The issue proposed leaning alternate rows toward opposite ends. The agent turned that into a dial, measured eleven settings, and took the base solver from 52,986 to **45,210** (PR #28, described in the interlude above). That single layout change beat each of our two planning changes.

The lesson we take from it: the issue that produced the biggest gain was the one that came with a measurement (23.3 row switches per order) and a tool to check it. A clear number to move did more than a clever mechanism.

### Orders bid for pickers (45,691)

Orders in the file are independent, so any order can go to any lane. When a picker is free, every waiting order now bids what it would cost that lane right now: a fixed, large amount for each stop whose pallet is away, about to be collected, or too low; and the fraction of stock taken for each other stop. The cheapest order wins. This is the auction from the early design note (`docs/design/advertisements.md`), at the one place it turned out to matter, and it is about twenty lines. Idle time fell from 14.1 to 9.5 per order, backtracking from 10.4 to 7.4, and the score to **45,691**: #32, with #30 at 44,681.

### Putting it together (42,138), then making it fast (42,001)

Merging the row lean into our branch gave **42,138**. Per order: row switches 23.3 to 13.9, idle 9.5 to 3.8, 156.9 timesteps in all.

A run took 70 seconds, too slow to experiment with. Profiling showed one function taking 85% of that: the distance field, rebuilt across the whole warehouse for every one of 43,000 walks, most of them a picker moving three or four cells. sinback asked whether this was a job for the BFS fields in the design note, and it was: once the shelf is built its slots are the only walls, so a field for each standing cell is computed once and read by every robot that walks there. Runs now take 19 seconds. Robots choose slightly different routes among equally short ones, which moved the score to **42,001**. The full run is now part of the default test suite, and pins the score.

### Searching the numbers

Thirteen numbers in the solver were chosen by hand: the auction's weights, when the runner considers a pallet urgent, how far the rows lean, retry counts, which end each picker starts from. They now live in one object, `lanes.Tuning`, and `fleet.search` hill-climbs over them, four runs at a time, with the solver's score as the objective. There is only one worklist, so fitting it as tightly as possible is the goal, not a hazard. Winners are confirmed by the referee before anyone believes them.

**The first search: 42,001 to 40,797.** Forty minutes on four cores ran 393 trials. 362 of them beat the hand-picked values, which says less about the search than about how arbitrary those values were. The median trial scored 41,257 and the best 40,797, confirmed by the referee and the strict simulator. Most of the gain came in the first 150 trials; after that the climb flattened. The winner adds random noise to the auction's bids (so ties no longer go to file order), makes the runner go for a pallet three times earlier, takes fewer low pallets along on a trip, and starts one picker from the other end of its lane. No trial got stuck, but this search never moved the rows' lean past the setting the layout work had found safe. The winning values are now the defaults.

### Reading the instructions again for clues

With the score at 40,797 (#28; the best score visible to us was 39,964), sinback asked whether `PROJECT_INSTRUCTIONS.md` held clues we had missed, and in particular what its mention of a Zipf-like distribution was for. Re-reading it line by line against the data gave a clear picture:

| | The top 10 SKUs | The other 90 |
|---|---|---|
| Share of all items | 44% | 56% |
| Share of the refill work | 73% | 27% |
| Stops per order, of 36.7 | 8.5 | 28.2 |

Refilling is a problem of the few busiest SKUs, and walking is a problem of the long tail. SKU 0 alone is in 995 of the 1,000 orders and needs 37 pallet-loads from three pallets. Our solver treated it like any other SKU.

Five lines of the instructions, read together, describe one device. "Carry a frequently-needed pallet with you." "You can still pick from docked pallets (yours or others')." A docked pallet picked from on row 39 "is refilled afterwards in the same timestep", and the robot "can take any other action during a refill timestep". Several robots may pick from one pallet at once. And "high-runner SKUs benefit from being parked near the fulfillment row; replenishment trips amortize across many orders". That is a **tanker**: a robot that keeps the busiest pallets docked to it, parks where every picker passes, and when it runs low simply drives to the bottom row and back, refilling all of them at once with no undocking, no re-gripping and no trip into a lane. sinback had pictured the same thing on first reading the instructions.

The conversation sharpened it. sinback pointed out that a robot can dock four pallets, not three; the limit of three applies only at the moment of refill, because a robot on the bottom row has no cell to its south, and a fourth could be swapped in with some maneuvering there. sinback also asked whether the tanker should prefer high-capacity pallets. All pallets of one SKU share a capacity, so there is no bigger pallet to choose, but the question changed which SKUs deserved a seat: ranked by refill work rather than popularity, SKU 4 (fifth most popular, but only 118 to a pallet, so 18 pallet-loads) beats SKUs 2 and 3. And sinback suggested the tanker and the refill runner be one robot that sets its load down as a stationary shelf when it has other refills to do.

We also noted two lines that are not clues. The instructions suggest starting with a "no-docking" solution, which is impossible on this data, and say every SKU's demand exceeds one pallet, which is false for 13 SKUs. The document was written by people iterating, not built as a puzzle box.

### The tanker we didn't build

The tanker was the agreed next step, and it would have been a week of the three-pallet runner's kind of trouble: new corridor geometry, a three-cell-wide robot beside the fulfillment cells, and a fresh set of deadlocks. Before starting, we asked what it could possibly be worth. That took two minutes: run the existing solver on a doctored worklist in which chosen SKUs have a capacity of 100,000 and so never run out. The result isn't a valid solution, but it is an upper bound on what any improvement to refilling could gain for those SKUs.

| Doctored worklist | Score | Refills |
|---|---|---|
| As is | 40,797 | 269 |
| SKU 0 never runs out | 40,751 | 226 |
| SKUs 0, 1 and 4 never run out | 40,504 | 180 |
| The top 10 never run out | 40,262 | 123 |
| Nothing ever runs out | 39,563 | 0 |

**With refilling abolished entirely, the score improves by 3%.** A perfect tanker for SKUs 0, 1 and 4 would gain under 1%, which is within the noise from one run to the next. The three-pallet runner, the auction and the row lean had already made refilling nearly free: pickers were idle 3.8 timesteps per order.

So the tanker was dropped, along with the fourth pallet and a plan to schedule refills with foresight around a fixed sequence of orders. All three polish a cost that is almost gone. We think the reading of the instructions is right, and that a tanker is probably the designers' intended trick. It is simply the answer to a problem this design no longer has. In a design where robots carry their shelves with them it might be the centre of everything.

The lesson is the one this milestone keeps teaching, in its cheapest form yet. An upper bound that costs two minutes should come before a build that costs days. The estimate we would have made from reasoning alone ("44% of the refill work!") pointed the wrong way.

### What the same experiment said to do instead (38,268)

If refilling is worth 3%, then a robot that does nothing but refill is nearly wasted, and it was a fifth of the fleet. sinback had said more than once that a dedicated refiller felt wrong. The table above is the evidence for that instinct.

The pallet counts still give only four lanes full coverage, so there is no fifth lane. But lanes are two cells wide, to let the runner pull pallets out, and that is room for two robots. So the fifth robot now **floats**. When no pallet is close to running dry, it takes an order from the same auction as everyone else and works it in whichever lane's own picker has the most left to do. If a picker ends up waiting on an empty pallet, it breaks off mid-order to refill (holding items doesn't stop a robot hauling pallets) and then resumes.

The first run looked like a failure: the runner picked 10 orders and the score didn't move. Its test for "is a refill due soon" looked three times further ahead than the runner's own trigger for refilling, so something was always due. With the two set equal it picked **105 of the 1,000 orders** and the score fell from 40,797 to **38,268**, confirmed by the referee and the strict simulator. Every robot is now busy for about 97% of the run; before, the runner was idle for roughly 40% of it.

Two robots sharing a lane can each rest on the cell the other wants, and the planner never swaps two robots. A robot that fails to plan eight times in a row now steps a few cells aside. None of the nine runs we tried got stuck. That was a surprise after the three-pallet runner, and we credit the earlier work: the runner already entered lanes as a three-cell-wide object, so a single robot sharing one was the easier case.

### Making the solver faster, part two

With a search that wants hundreds of runs, speed mattered again.

- **PyPy** runs the solver unchanged (it uses only the standard library) and gives byte-identical output, but took a 19-second run only to about 12. The run is too short for its compiler to pay off. Free-threaded Python wouldn't help at all: each run is one thread, and the search already uses every core with separate processes.
- **A fast path did as much.** 98% of walks are unobstructed, so `Chain.walk` first tries to follow the distance field straight to the goal and only falls back to the timed search when something is in the way.
- **A profile then showed where the rest went:** about 450 walks, 1% of the total, that searched to their node limit and failed. Most were doomed from the start, because the goal cell was booked by another robot far into the future. They now fail at once.
- **The search stops a trial as soon as it has lost.**

A run takes about 14.5 seconds. We talked about rewriting the solver in Rust, which would be far faster, and decided against it for now: the design is still changing, and this code's hard part is its deadlock behaviour, which is easy to break in a port.

### A second search (37,106)

With the runner picking orders, the search ran again with "when may the runner pick" among its numbers: 520 trials, 37,291 after 51 of them and one late improvement to **37,106**, confirmed by the referee and the strict simulator. That is the best valid score we have. It uses no head-on swaps.

### One-cell lanes: a long detour that hasn't paid yet

Everything from here to "Ideas we set aside" is about one idea, and it is told in full because it has cost more than a day and has not yet beaten 37,106.

**Why it looked right.** Every robot was busy, so only walking was left: per order about 52 moves crossing the lane, 14 switching between its two rows, 15 in the corridors. Row switching exists only because lanes are two cells wide, and they are two cells wide only so that the runner can pull a pallet down out of the row above. In a lane one cell wide a robot reaches both rows from the same cell.

**We bounded it first, as with the tanker.** On the doctored worklist where nothing runs out, with four pickers:

| | Two-cell lanes | One-cell lanes |
|---|---|---|
| Mean score, four seeds | 39,528 | 36,022 |
| Row switches per order | 13.8 | 0 |
| Corridor moves per order | 14.6 | 11.8 |

About 9%, even though setup took longer (each pallet has to arrive from directly below its slot, so a column fills from the top down).

**sinback tested two instincts along the way, and asked for numbers rather than reasoning.**

- *Scoot the shelf down, off the fulfillment row.* We predicted it would cost two corridor moves per row. It did: 38,081 as is, 38,461 one row down, 38,434 two rows down. But two rows down was no worse than one, which the reasoning had not predicted; something about a less crowded top of the warehouse compensates.
- *Gaps in the top row ("pigeonholes") so robots can reach row 0 mid-lane.* For fulfilling, this helps only the top lane, whose trip is already the shortest. But the idea came back as the answer to a different question.

**Refilling in a one-cell lane: chimneys.** Nothing can be pulled down out of a row any more. A pallet at the *end* of a row, though, can be slid sideways into free space. Leave the same column empty in every row and you have a chimney: a vertical passage that gives each row two more open ends. The runner stands under an end pallet, docks it on its north side, slides it into the chimney and drives straight down. The two-pallet rows need 50 of the 54 shelf columns, so there is room for exactly four chimneys: ten open ends per row with the corridors.

sinback had pointed out that most pallets never need refilling, and that those belong in the narrow places. That became the layout rule. Each stretch of row between two gaps is a stack with two open ends. The pallets that need the most refills go at the ends, and the ones that never need one fill the middles, where they can't be reached and never have to be. The count worked: of 250 refills, the worst row needs 27 reachable slots and has 30. A pallet behind others is reached by setting the outer ones aside on the open floor first; of 248 trips, 184 had nothing in the way.

**It worked and it lost.** The referee accepted the run at about 45,400, against about 37,600 for wide lanes over the same seeds. A chimney is one cell wide, so one pallet per trip: 243 trips where the wide design makes 124. One runner could not keep up, and pickers stood idle 22 timesteps per order. This was the wall the first fleet version hit at 52,986, for the same reason. We had predicted "roughly parity".

**A wrong guess.** We suspected the booking rule: a picker may not stop on a cell that the runner has booked for later, and the runner books its route far ahead. We added a way round it. It made no difference in narrow lanes and about 0.6% in wide ones. It stays in the code, switched off.

**Swaps, and five robots.** The fifth robot can't share a one-cell lane unless two robots can pass, which is what led sinback to allow head-on swaps (see "Changing our minds about swaps" below). With them, on the worklist where nothing runs out:

| | Mean score | Orders picked by the fifth robot |
|---|---|---|
| Four pickers | 36,131 | 0 |
| Five robots sharing lanes | 31,175 | about 175 |

sinback worried about a robot stuck behind another that is standing still to pick: a standing robot can't be passed under any reading of the rules. The order list says the worry is fair. Every one of the 1,000 orders needs some SKU more than once; 65% of stops are a single pick, but each order's longest stop averages 8.3 picks and the longest anywhere is 20. So we built what sinback suggested: pickers book picks in short bursts, and between bursts a waiting robot may trade places with them. Measured, it made no difference (31,122 against 31,175), and the trade never fired: the route search already finds about 120 swaps per run among robots that are walking, and pickers lose under one timestep per order to waiting. The concern was right in principle and small in practice, and now we know rather than assume.

**Everyone fetches their own refills (about 38,300).** 31,175 is before refills. To stop one runner being the bottleneck, any robot can now run a refill trip, with a claim on the pallets involved, and a picker whose remaining pallets are all empty goes and refills one itself, carrying its order along. That took the real worklist from about 45,400 to 38,671, and a search has since reached 38,294. Shared trips from the bottom row, which opens onto empty floor and had been limited to one pallet per trip by mistake, steadied it: four seeds now land within 200 of each other, where before they ranged over 4,700 and some runs got stuck.

**The search found a bug.** One tuning crashed the solver on an assertion. The fifth robot had chosen a refill target whose way out was blocked by a pallet another robot had already claimed, and set that pallet aside; the other robot then went to dock a pallet that was no longer in its slot. A pallet now counts as taken if it, or anything that would have to be moved to reach it, belongs to another trip. The search now reports a crashing trial and carries on, which makes it a bug-finder as well as a tuner.

**Mixed widths.** sinback proposed wide lanes only where refill demand is highest. Our arithmetic said no lane quite pays for being wide (a wide lane costs its picker about 3,500 robot-timesteps of row switching and saves about 37 per refill in the row above; the heaviest row needs 76). We said the refactor would take hours; sinback doubted it, and it took under one. Real worklist, swaps on, four seeds, lane widths from the top down:

| Layout | Mean score | | Layout | Mean score |
|---|---|---|---|---|
| 2222 | 37,838 | | 2111 | 39,928 |
| 1111 | 38,772 | | 1112 | 40,467 (one run stuck) |
| 1211 | 39,316 | | 1221 | 40,728 |
| 1121 | 39,737 | | 2112 | 41,228 |

No mixed layout beats either pure one. The sign of the arithmetic was right and its reason was wrong. One wide lane out of four costs about 5 row switches per order averaged over all pickers, so about 20 for the robot in that lane, against 14 in the all-wide design. The all-wide design is cheap because of the row lean, and a mixed shelf can't use it: it places pallets by refill need so that the narrow lanes can reach them.

**Four pallets per trip.** sinback also raised carrying four. A robot with four pallets is three cells wide and three tall, so it fits only on open floor: bottom-row pallets only. That row needs about 28 refills in the whole run, so a fourth pallet saves perhaps two trips. Real, and too small to build yet.

**Where the narrow design stands.** About 38,300 against 37,106 for wide lanes, with a bound of about 31,200 once refills are cheap. The gap is refill trips: 220 where the wide design makes 126. The largest piece not yet tried is shared trips through the corridor ends, which are three cells wide.

### Checked before building: rare SKUs that could stay in the racks

Fulfilling orders during setup came up, and with it a sharper idea from sinback: a SKU needed by only a handful of orders could be left in the racks and never docked at all, which would also free the layout for the SKUs that matter. The order list rules out the extreme case. No SKU is rare: the least-ordered one (SKU 93) is in 167 of the 1,000 orders, and 13 SKUs are in fewer than 200. Leaving SKU 93 in the racks would mean 167 walks out to them, where moving its two pallets once costs about 110 robot-timesteps.

What remains of the idea is still open: all five robots haul during setup, so reordering that work saves nothing by itself, but a robot walking back empty-handed for its next pallet could be picking for an order as it goes.

### Setup, measured and shortened (36,533)

sinback proposed fulfilling orders during setup. Before building anything we measured what setup is made of, from the 37,106 solution file:

| Setup phase | Robot-timesteps |
|---|---|
| Hauling a pallet | 7,560 (56%) |
| Walking empty | 4,788 (36%) |
| Docking and undocking | 980 (7%) |
| Idle | 122 (1%) |

That answered the question in an unexpected direction. Picking during setup has almost no ceiling: a pick costs a timestep whenever it happens, a picker crosses its whole lane on every order anyway, and robots are idle for only 1% of setup. But over a third of setup was robots walking back empty-handed for the next pallet.

So a haul now carries up to three pallets. A rack aisle has racks on both sides: after taking one pallet on its north side, a robot docks one from each side as it stands, with no re-gripping, and carries them all up. The first goes straight into its slot, and each side pallet is set down below its slot, taken from the south and pushed in, the way the refill runner already does it. Setup alone, checked by the referee, finishes at timestep 2,266 with two pallets per haul and 2,218 with three, against 2,686.

The referee caught one bug: a pallet dropped into its slot in the middle of a chain was not checked against paths other robots had already booked through that cell.

For a while the numbers didn't add up. Setup was 440 timesteps shorter, but full runs over four seeds were only about 200 better, and the tuned default got slightly worse. The reason is the one this milestone keeps meeting: the tuning, including its random seed, had been fitted to the old setup, and any change to the early moves reshuffles the luck. A third search, with the haul size among its numbers, found **36,533**: 573 better than 37,106, more than the whole setup saving. All 20 of its best trials used three-pallet hauls, and none used swaps. The referee and the strict simulator confirm it.

A gain from a design change and a gain from a lucky seed don't add by themselves. They add once the search is rerun on the changed design.

We also checked two related ideas with numbers and set them aside. The refill runner can't do setup work on its way back up, because every one of the 240 pallets is needed from the first order. And clearing away the pallets of SKUs that are finished doesn't help: even with orders sequenced purely to finish SKUs early, only three SKUs can be done by the halfway point, and a picker walks past an empty slot just as it walks past a full one.

### Three studies of the best run, done by other agents

With a search running and nothing to do but wait, sinback proposed studying the best solution file for lessons, and farming the work out. Three analysis issues went to other agents, each with one question, a fixed method, a table to deliver and a self-check; all three came back with green CI and no change to the solver's behaviour (`docs/analysis/`).

- **What distinguishes a good seed (100 seeds).** Scores average 37,912 with a standard deviation of 226. Good runs differ from bad in three unrelated ways: less backtracking and idling per order, a less ragged finish (a picker sits finished for 83 timesteps in the best ten runs and 230 in the worst ten), and a fifth robot that picks a couple more orders. Setup, lane balance, row switching and corridor moves don't vary at all.
- **What pickers wait for.** Six pallets cause half of all backtracking, all of them the busiest SKUs at the lane ends, and the usual cause is not stock: the picker's standing cell is booked, most often with the fifth robot on it. One wall pallet (SKU 34, a single-pallet SKU every lane depends on) accounts for 314 idle timesteps.
- **A refill audit.** 271 refills against a floor of 212. Companions are not taken too early: without them the score is about 4,250 worse. Pickers almost never wait on a refill.

They also corrected us three times. We had said an arbitrary seed averages about 37,700 (it is 37,912). Our own measuring script counted each order's first move along its lane as backtracking, overstating it by exactly one move per order; that is fixed. And we had put the ragged finish at "at most about 70 timesteps", by dividing the idle time by five, when what matters is the last robot to finish: about 146 between good runs and bad.

**One "obviously simple" follow-up that lost badly.** The audit found 45 pallets refilled late in the run and less than half used by the end. So we tried not refilling a pallet when the SKU's pallets, between them, already held everything the rest of the run needed. Over four seeds the score went from 37,065 to 38,893. The stock exists, but in another lane's pallet, and the pickers in this lane still run dry; the refills happen anyway, later, one pallet at a time, after someone has waited. The option was removed. A refill that looks wasteful at the end of the run was cheap insurance at the time it was made.

sinback then suggested the narrower rule: stop making refills ahead of need only once few orders remain to be handed out. Over four seeds, with that cutoff at 0, 5, 10, 20, 40 and 80 orders, the mean score was 37,065, 37,046, 37,193, 37,282, 37,352 and 37,807. A cutoff of 5 is indistinguishable from none, and every larger one is worse. Both versions were removed. With five robots working in parallel, "few orders left to hand out" still means dozens of picks in progress that depend on those pallets.

### Two fixes from the studies, measured: one lost, one won (36,334)

The studies suggested two changes. We judged both on mean score over many seeds, because one seed moves the score by more than either change could.

**Dealing the last orders largest-first: lost.** Study 01 found that a picker sits finished for 83 to 230 timesteps at the end. The idea: with few orders left, hand out the largest first so the small ones even out the finish. Means over eight seeds: off 37,046; last 8 orders 37,053; last 15, 37,061; last 30, 37,113; last 60, 37,261. No cutoff helped and large ones hurt, because the largest order is usually not the cheapest one for the lane that asks. Removed.

**Who is on the picker's standing cell?** Study 02 found that half the backtracking comes from a booked standing cell, "often with robot 4 on it". We instrumented the solver (four seeds) to ask what robot 4 was doing each time. Of 655 occasions when a robot skipped its next stop in line:

| Why the stop was skipped | Occasions |
|---|---|
| Standing cell booked by the fifth robot while it was picking an order | 208 |
| Standing cell booked by the lane's own picker (the fifth robot is the one skipping) | 194 |
| Pallet away being refilled, or not back yet | 190 |
| Standing cell booked by the fifth robot on a refill trip (body or dragged pallet) | 36 |
| Pallet out of stock | 17 |
| Other | 10 |

So it is not refilling that gets in the way. It is two pickers in one lane wanting the same pallet at the same moment, which happens because both want the busiest SKUs. The robot on the cell has booked it "forever" (nothing is re-planned, so a resting robot is assumed to stay), and the other robot skipped the stop and walked back for it later.

**The fix: wait once.** If another robot is standing on the cell for the next stop in line, the picker waits one nap (3 timesteps) before skipping. Paired over 32 seeds, the mean fell by about 120 timesteps (standard error about 50); waiting twice or four times was worse (37,329 and 37,209 against 37,046 on eight seeds). The best of the 25 seeds we tried scores **36,334**, accepted by the referee, with no head-on swaps.

Lesson: the study pointed at the right place but the wrong cause. Counting what the blocking robot was doing took one small script and changed the fix from "keep the refiller out of lanes" to "wait three timesteps".

### Checked before building: a second copy of the busiest pallets

Since two pickers in a lane collide over the busiest pallets, one idea was a second copy of those SKUs elsewhere in the lane (or against a wall), so the two robots stand at different cells. Before building it we measured the most it could give: a doctored planner in which robot bodies never block each other on the standing cells of the top K SKUs' pallets. (Not a legal solution; only the solver's own count matters here.) Sixteen seeds each, paired against the unchanged solver (mean 36,936):

| Standing cells shared | Mean | Change | Standard error |
|---|---|---|---|
| top 5 SKUs | 37,052 | +115 | 74 |
| top 10 SKUs | 36,763 | -174 | 98 |
| top 20 SKUs | 36,938 | +2 | 114 |
| all 100 SKUs | 36,510 | -426 | 82 |

The first three rows are not distinguishable from no change, and they don't even move in one direction. Only removing every standing-cell conflict in the warehouse shows a clear gain, about 1.2%, and no layout can do that. A second copy would cover a handful of SKUs at best and costs a pallet the other lanes need, so we did not build it.

### Setup as its own problem (2,218 down to 1,794, and 36,096)

The user's observation: the whole problem has one best answer that is hopeless to find, but setup feels far less bad. It is. Every pallet's start and slot is known at timestep 0, nothing in it depends on the orders, and the seed never touches it (seeds 1, 2 and 300 all end setup at 2,218). A setup-only run takes one second and returns one exact number. So setup should be optimised directly, not judged through full runs that wobble by 250 timesteps.

What we measured first, each before building anything:

- **Moving SKUs between columns to shorten hauls: not worth it.** Total haul distance is 6,725 cells. Letting every SKU sit up to 5 places from its demand rank saves 378 cells (at most about 76 timesteps of score); ignoring demand altogether saves 1,631 (at most about 326) and would undo the picking layout. Dealing a SKU's copies among its rows differently saves nothing: today's rule is already the shortest.
- **Robots already take the nearest pallet**, so the empty walk to the first pallet (16% of setup) had no cheap fix.
- **Where the time goes:** 67% of setup is moving with pallets, and three-pallet trips are 76% of all setup time. Half of each such trip (61 of about 122 timesteps) is delivery, and delivery grows with how far apart the three slots are: 26 timesteps when they lie within 10 cells, 68 when 25 to 45 apart. The pallets that ride along were chosen only by how near they stand in the racks.

Two changes followed, both off by default for now:

1. **Choose riders by slot too** (`Tuning.haul_match`): weigh the distance from a rider's slot to the first pallet's slot, and deliver the nearer slot first. Setup ends at 2,076 at weight 1. Over 48 seeds the full score falls by 144 (standard error 40).
2. **Search the plan** (`python3 -m fleet.setup_search`): every pallet gets a number added to its distance whenever a robot chooses what to haul, and a hill climb changes a few numbers at a time, scored by setup length alone. All the booking machinery is reused, so every plan it scores is legal. Eight minutes on four cores: 2,076 to 1,930.

**Does a shorter setup stay ahead?** Over 16 seeds the 288-timestep shorter setup lowered the full score by only 139 (standard error 76), which looked like a leak. So we timed when the Nth order is fulfilled, old setup against new, over 12 seeds:

| Order | Old setup | Searched setup | Lead |
|---|---|---|---|
| 10th | 2,448 | 2,169 | 279 |
| 100th | 4,512 | 4,226 | 286 |
| 500th | 15,985 | 15,773 | 212 |
| 1,000th | 37,007 | 36,858 | 149 |

The whole saving arrives: the 100th order is done 286 timesteps sooner. The lead then shrinks over the next 33,000 timesteps of picking. With 12 seeds we can't tell whether that shrinking is a real effect or the picking phase's own noise piling up; either way the setup gain itself is exact and real, and the full run is a poor instrument for measuring it.

**A new move: step in beside the slot.** A side pallet used to be set down below its slot, walked round, re-docked from the south and pushed in. If the slot next to its own is still empty, the robot can instead step up into that empty slot, and the pallet on its side is then standing in its own slot: one undock and step back down. The referee accepts a full run that uses it. Without any search it takes setup from 2,076 to 1,990, and 77 of 148 riders are delivered that way. We built it before searching further, because the priority numbers are fitted to the moves the planner knows.

Then the surprise: the search with the new move reached 1,920, hardly better than the 1,930 it reached without. Two routes stalling at the same place says the greedy planner itself is the limit now, not the moves or the order. The searched plan spends 9,600 robot-timesteps on 240 pallets, 40 each: robots make about 6,800 loaded moves to deliver about 7,000 cells of pallet distance, so carrying three at a time is buying almost nothing over carrying one, because the three pallets a robot gathers in one rack aisle belong in slots far apart.

**The fleet dance, and a toy to test it.** The user proposed dropping the idea of trips altogether: pallets ride whichever robot is heading their way and get off when it stops heading their way, so the fleet sorts as it goes ("one fleet, one dance"). That gives a natural score, cells of pallet progress per robot-timestep: 3.0 if every robot always carried three pallets straight towards their slots, 0.73 for our best real plan. Before building it we wrote a frictionless toy ([`fleet/analysis/dance_toy.py`](https://github.com/sinback/atoms-not-electrons/blob/07cd72ad21d8cc0d07493e723b12db901606eb46/fleet/analysis/dance_toy.py), on `feat/multi-haul`: the real map, pallets and slots, but nothing blocks anything) and ran both styles in it. Trips with riders chosen by slot end at 1,116 (rate 1.25). The first dance rule we wrote ends at 1,168 at best. Its eager setting carries three pallets half the time and walks empty only 9% of the time, and is still slower: being full is not the same as making progress, and a pallet put down in the open has to be fetched by a robot walking empty.

**The sweep, borrowed from grid networks and lifts.** A second dance rule split each pallet's journey in two: feeders carry rack neighbours straight to one row of the floor (the bus line), buses sweep along it like a lift, carrying only pallets going their way and setting each down at its column, and lifters put them into slots. Counting the pallets that must cross each grid line gives a true floor for loaded movement: 2,367 moves with three seats (1,273 east-west, 1,094 north-south), against about 3,800 for the toy's trips. The sweep lost clearly in the toy: 1,616 at best against 1,116 for trips (1,396 against 1,006 with four seats). It handles each pallet six times instead of twice and walks empty 36% of the time.

The arithmetic says why no dance of this kind can win here. Trips make about 1,400 more loaded moves than the floor, which is 6 per pallet. Every hand-over costs 2 robot-timesteps per pallet, before any walking to reach it. So even a perfect dance with one hand-over per pallet could gain at most 4 robot-timesteps per pallet, under 200 timesteps of setup, and that only with nothing blocking anything. Hauls here average 29 cells; passing pallets between vehicles pays when journeys are long compared with the cost of a hand-over, and ours are not.

**What the friction is made of.** The toy's trips end at 1,116 and the real planner's at 2,076, so almost half of real setup is friction. We took it apart by switching frictions off in the real planner:

| Setup planned with | Ends at | Saved |
|---|---|---|
| Everything real | 2,076 | |
| Robots can't block each other | 1,928 | 148 |
| Pallets don't block walking either | 1,583 | 345 |
| The toy (no grip sides, no staging, no order in which racks must empty) | 1,116 | 467 |

Robots getting in each other's way is the smallest part. The rack blocks are worth more than twice as much, and all of it is loaded walking: a robot with a pallet on each side is three cells wide and cannot go where an empty robot can (empty robots lose nothing to detours). The largest part is handling and ordering: 490 docks and 490 undocks where 240 of each would do, the 15 pallets staged and hauled twice, and trips that are longer than the toy's because pallets must leave in a workable order.

**A map of the friction, and what it showed.** `fleet/analysis/lanes/setup_friction_map.py` lists every walk between two dockings and counts its moves beyond the straight-line distance. Loaded robots make 1,650 such detour moves (16% of setup); empty ones 64. We expected the rack blocks to be the trouble. They are not: gathering inside the racks accounts for under 200. The worst walks are all the same kind, for example a robot with a pallet on each side going from (30, 1) to (32, 7), 8 cells away, in 60 moves. It is in the middle of one lane and needs the next lane but one. The rows between are already filled, so they are walls 54 cells long, and it walks out to the end of the lane, round, and back in. The same thing happens to a robot arriving from the racks with three pallets for a slot in the middle of the shelf (608 detour moves over 69 such walks).

So the shelf gets in its own way as it is built. The fix is an order, as the user guessed: fill the far rows first, and a loaded robot walks up through rows that are still empty. `Tuning.top_first` adds a cost per row of depth when a robot chooses what to haul. With no search, setup goes from 2,076 to 1,956, and with the step-in move from 1,990 to 1,873; detour moves fall from 1,650 to about 1,170.

**The trapezoid.** The user's refinement: fill every row from its two ends inwards, with the lower rows trailing, so a doorway stays open through the middle of the whole shelf, the slots being filled are always beside it, and one trip can serve several rows. (The same conversation dropped the idea of a fourth pallet on the robot's south side: width is what the map says hurts.) We tried it two ways with the step-in move on, against 1,873 for far-rows-first alone:

| Fill order | Setup ends | Loaded detour moves | Empty moves |
|---|---|---|---|
| Far rows first (weight 1) | 1,873 | 1,100 | 1,931 |
| Trapezoid as a cost, mild (1, 1) | 1,988 | 1,238 | 2,159 |
| Trapezoid as a cost, strong (4, 4) | 2,244 | 744 | 3,070 |
| Trapezoid as a rule: only the 8 outermost empty slots of each row are open | 1,930 | | |

The doorway works: the strong version cuts detours by a third. But the robots pay for it elsewhere. A robot told whose turn it is no longer takes the pallet beside it: empty walking rises by more than a thousand moves and fewer pallets ride along (100 riders, down from 138). The rule version was removed again; the cost stays as `Tuning.sides_first`, off.

What this says is that the order is right but our way of imposing it is wrong. Every robot still decides for itself, one trip at a time, and we lean on it with weights. An order that keeps the shelf open *and* keeps robots fetching nearby pallets has to be planned for the whole fleet at once: decide the filling sequence first, then choose which robot fetches what so that the next pallets due are near where robots already are.

**Three in a row, and a better instrument.** Thinking about which side each pallet hangs on at a closing doorway gave a neat move: a robot steps up into an empty slot with pallets on its west and east sides (two undocks), steps back down, and the pallet on its north side is in the slot it just left (one more). Three neighbouring slots in five timesteps. We built it and it did not help, because the chance to use it comes up only 2 to 16 times in a whole setup: the three pallets must have neighbouring slots *and* each must stand on the correct side of its rack aisle. Fetching a matching rider from further away cost more than the move saved. Removed.

Testing it exposed a weakness in how we had judged setup changes all day. One greedy run moves by tens of timesteps when anything at all changes, so one run per setting says little. The fix is the same idea as seeds for the full run: score each setting on the same 16 plans, each nudged by tiny random per-pallet priorities, and compare pairwise. Re-checking the day's claims this way (means over 16; standard errors 11 to 20):

| Setup setting | Mean setup length | Against none |
|---|---|---|
| None of today's changes (jittered) | 2,413 | |
| Riders by slot, weight 0.5 / 1 / 2 | 2,120 / 2,059 / 2,085 | -293 / -354 / -328 |
| Weight 1 + step-in | 2,029 | -384 |
| Weight 1 + far rows first (1) | 2,020 | -393 |
| Weight 1 + step-in + far rows first (1) | 1,952 | -461 |
| Weight 1 + step-in + far rows first (2) | 1,913 | -500 |
| ... + ends inwards (0.25) | 1,985 | -428 |
| ... + prefer riders that can step in | 1,966 | -448 |
| ... but at most two pallets a trip | 2,004 | -409 |

So choosing riders by slot is by far the largest gain, step-in and far-rows-first are each worth about 30 to 40 alone and about 100 to 150 together, and filling from the ends inwards, preferring step-in riders and smaller trips all lose. We removed the losing settings. (We also checked whether smaller trips pay late in setup, when the shelf is nearly full: no. Three-pallet trips cost 28 robot-timesteps per pallet in the first third of setup and 38 in the last, but one-pallet trips cost 46 and 65.)

**Banking it (36,096).** At the end of the day we ran the setup search for 25 minutes on the three moves that survived (3,328 plans scored): setup ends at **1,794**. Then came sinback's question: were the switches actually on? They were not. Every setup improvement of the day was still off by default, because each had been added behind a setting for comparison. The four settings now default to one file, `fleet/setup_plan.json`, so they can only change together, and the setup test fails unless all are on and setup ends at the planned timestep.

On the new setup, 40 seeds average 36,712 against about 37,000 before, the 300 or so that the shorter setup predicted. The old best seed had been fitted to the old setup and scored 37,148 on the new one, so the gain only shows after re-fitting: a 28-minute tuning search (249 trials) found **36,096**, accepted by the referee, with no head-on swaps. Per order the pickers spend 154.7 timesteps, the same as at 36,533; all of the gain is setup.

What the day came to, in order of size: choosing riders by slot (about 350 timesteps of setup), step-in and far-rows-first together (about 150), the setup-only search (about 120). What lost: hand-over dances in two forms, filling rows from the ends inwards, three-in-a-row drops, smaller trips, moving SKUs between columns. And one process lesson on top of the rest: a feature behind a switch is not shipped until a test says the switch is on.

A floor, for scale: 6,986 cells of pallet distance at three pallets a trip, plus one dock and one undock per pallet, spread over five robots, is about 560 timesteps. It is unreachable (no empty walking, no gathering, no walking round a pallet to push it in), but it says 1,930 is far from the end.

Lesson: when one part of a problem is deterministic and cheap to score, cut it out and optimise it alone. We spent days judging everything through one noisy number.

### Refilling, re-measured: it is 12.6% of the score, and most of a trip is inside the shelf

On 3 December sinback came back to refilling with yesterday's question, "are the pallets the agents?", and asked three things about the 36,096 file. Answering them overturned a number we had quoted for days.

**Refilling costs about 4,600 timesteps, not 3%.** With pallets that never run out the solver scores 31,919 on every seed, against a mean of 36,533 over six seeds as it is. The 3% was measured when robot 4 did nothing but refill, so taking refills away only removed the pickers' waiting. Since robot 4 picks whenever it is free, every timestep of refilling is a timestep of picking lost. Nobody re-measured after that change, and the day before this entry we wrote that no ceiling in the design was as large as the thousand timesteps separating us from #18. Lesson: a bound belongs to the design it was measured on. When the design changes, the bound is stale.

**Where a refill trip goes** (`fleet/analysis/refill_time.py`, on the 36,096 file). Robot 4 makes all 117 trips and spends 52.5% of its time after setup on them. Of a trip's 154 timesteps, 35 are the walk to the first pallet, 26 collecting the others and getting out of the lane, 25 down to the bottom row, 27 back up, 24 putting each pallet away, and 17 docking, re-gripping and walking back to picking. So about 100 are spent inside the shelf and only about 52 on the journey. Every multi-pallet trip takes its pallets from a single row, on average 11 columns apart.

**Two ideas measured and set aside the same morning.** Head-on swaps on by default: 306 timesteps worse over 16 seeds (standard error 68), though every other setting was fitted with them off, so we hold that loosely. "Temporary wall destruction", meaning doorways through the shelf rows: letting empty robots walk through shelf pallets shortens the walk to the first pallet only from 35 to 30 and does not move the score, because that walk is distance along a 54-cell shelf, not detour. Pickers gain nothing from doorways either: all 1,000 orders are picked within one lane, which is what the alternating rows were designed for.

**The bus stop.** sinback's idea: a pallet that is running low advertises it; a picker already walking that way carries it to the end of its row and sets it down there, where it can still be picked from; the refiller collects from the row ends and never works inside the shelf. Each row has 4 to 9 empty slots at one end beside a corridor, so the stops already exist. Before building, a bound ([`fleet/analysis/bound_busstop.py`](https://github.com/sinback/atoms-not-electrons/blob/07cd72ad21d8cc0d07493e723b12db901606eb46/fleet/analysis/bound_busstop.py), on `feat/multi-haul`): a refill trip costs only the walk to the row end, three timesteps to dock, the journey down and back, and three to undock; the pickers' part is free; pallets are unavailable only while the refiller has them.

| Six seeds | Mean score | Orders picked by robot 4 |
|---|---|---|
| As it is | 36,533 | about 115 |
| Bus-stop bound | 34,413 | about 141 |

About 2,100 timesteps, the largest bound we have measured for anything short of removing refills altogether. The pickers' share is not free in reality: perhaps 8 timesteps per pallet for the two legs, around 2,200 robot-timesteps or 440 of score, and a picker carrying a pallet fills both cells of its lane. But even a third of the bound would pass the two scores above us.

**What the bound is made of, and what it can afford.** Three follow-ups the same morning:

- *The busiest pallets are already at the row ends* (SKU 0 is one column in, SKU 1 two; the median refill is three columns in). So the 100 timesteps a trip spends inside the shelf are not walking along rows. They are gripping: 573 dockings for 269 refills, because to carry three the robot pulls each pallet into the lane, sets it down and takes it again on a side, and reverses that to put it back.
- *A fixed cluster does not work.* If the three most-refilled pallets of each row always travel together from one cell, the mean score is 36,469 when full ones are topped up and 37,200 when only low ones go (139 trips, up from 117), against 36,533. The pallets that are low at any moment are rarely the same three. The bound's 2,100 comes from docking *whichever* three are low at once, which needs pallets that move to the stop.
- *How much carrying it can afford.* The bound charged the pickers nothing. Charging the lane's picker a toll of standing still, per pallet, when it goes to the stop and again when it returns:

| Toll per pallet, each way | Mean score (six seeds) |
|---|---|
| As it is, no bus stop | 36,533 |
| 0 | 34,413 |
| 6 | 35,024 |
| 10 | 35,430 |
| 15 | 35,807 |
| 25 | 37,021 |

Each timestep of toll costs about 100 of score, and the idea breaks even at about 21 timesteps per pallet each way. Pulling a pallet out, carrying it a few columns the way the picker was going, and pushing it into a stop slot is about 4 actions plus some awkwardness, so there is room.

**A first build that lost: the gap.** The stop needs a place where a robot has a pallet to its north, west and east at once. An empty slot in a row is such a place: a robot standing in it has the neighbouring slots on its two sides. So step one was to leave one slot empty near the busy end of every row, put the row's two busiest pallets either side of it, and let the refiller dock them by stepping in (`Tuning.gap`, off by default). It did what it was meant to do to the gripping: dockings after setup fell from 1,146 to 828 and walking round pallets from 308 timesteps to 74. And the score got worse, over 8 seeds:

| | Against today |
|---|---|
| The gap layout alone, pallets gripped the old way | +339 (standard error 160) |
| Plus docking from the gap | +823, then +601 after a fix |

Two causes we could measure. The layout: spreading the two busiest SKUs either side of an empty slot costs the pickers about 2 timesteps per order along the lane and 1 in row switches. And the order of the trip: the first version returned the gap pallets last, so SKUs 0, 1, 2 and 4 were away for 108 timesteps per refill instead of 83; returning them first recovered about 220 of the loss but not the rest. The bound never saw either cost, because in the bound the pallets never moved and the stop was nowhere in particular. A bound that leaves out the geometry is a bound on the idea, not on any build of it.

### Going back instead of starting over: checkpoint search (35,985)

Every search we had run changed something global, a seed or a weight, and ran the whole thing again from timestep 0. sinback asked whether there was a smarter way to re-plan. A research agent read our planner and the multi-robot path-finding literature and came back with one recommendation: large neighbourhood search (keep a whole valid plan, destroy part of it, repair that part, keep the result if it is better; MAPF-LNS, Li et al., IJCAI 2021), in the form that fits a planner like ours. Removing one chain from the middle of a plan is hopeless, because every later decision was made around it. So the part to destroy is "everything after timestep t": save the solver's whole state every 500 timesteps, go back to one of those checkpoints, make one decision differently, re-run only the rest with the planner we already have, and keep the new ending if it finishes sooner.

`fleet/checkpoint.py` is that search, and it knows nothing about lanes: a solver takes part by providing eight small things (a clock, advance, finished, score, snapshot, restore, nudge, solution text). sinback asked for that separation because another agent is designing a different layout. For the lanes solver the work was moving the clock out of a local variable so `solve()` can stop and resume, snapshots of the solver and the bookings table (0.05 seconds each), and four kinds of nudge: a robot waits a few timesteps, the next order handed out is the second or third cheapest, refills count as due sooner or later for a while, and the sidestep choices are reseeded.

Four rounds of six minutes on four cores took the 36,096 run to **35,985**: 571 tails tried, 9 kept. The plan is four decisions, all after timestep 32,000: three times "hand out the second-cheapest order", once "refill a little sooner for a while". That is where the seed study had said the slack was, in the ragged finish, and where our two hand-written fixes for it had both lost. The file is accepted by the referee, has no head-on swaps, and is what `python3 -m fleet` now writes by default.

Two bugs, both caught by checking a result two ways (replay the plan from scratch and compare the file byte for byte; give the file to the referee):

- Restoring a checkpoint cut the action list back to its saved length. After an abandoned attempt, that left part of the abandoned attempt in place, and the referee rejected the file: a robot with two actions in one timestep. A snapshot must share nothing that changes later.
- A plan saved after several rounds replayed to the same score and a different file. Nudges a run is *built with* stay scheduled inside every snapshot, so going back past one does not undo it; the plan was dropping them as if it did. Our first long run, and our first advice on how long to search, came from that version and understated what rounds can do.

The full-run test now reaches its pinned score the hard way: stop, save, run on, abandon that, go back, finish.

### The lanes design's ceiling

sinback's closing question for this design: how good could it ever have been? We have three rungs, each a doctored run of the real solver or arithmetic on measured numbers.

| | Score | What it assumes |
|---|---|---|
| Where we finished | 35,985 | The best run. The mean over seeds, which the two bounds below should be compared with, is about 36,500 |
| Refill trips with no handling inside the shelf | 34,413 | The bus-stop bound: any three low pallets dock at once at the row end, and the pickers' share of the work is free |
| The least refilling the worklist allows | about 32,800 | The 212 refills that demand forces, three to a trip, each trip only the journey to the bottom row and back with six dockings, added to the row below |
| No refilling at all | 31,919 | Pallets that never run out. Identical on every seed |
| No refilling and no setup | about 30,100 | The same, less the 1,794 timesteps of setup |
| Any design at all | 13,102 | 65,506 picks and fulfills shared among five robots, with no walking |

So the honest ceiling for these four lanes is about **32,800**, and nothing short of removing refilling from the problem gets a lanes solver under 31,900. We finished about 10% above that ceiling. Of the gap, more than half is refill handling inside the shelf, which we bounded and could not build our way into (the gap experiment lost 600, though PR 36 later showed that such changes look worse than they are until the refill thresholds are retuned, and we did not retune). The rest is refill trips that cannot be avoided.

What the ceiling says about the design is plainer than what it says about our work. With endless stock the five robots still spend 140 to 158 timesteps on an order, 64 of them picking and 74 to 91 walking. Each order has 36.7 different SKUs spread along a 54-cell lane, so each order is a full sweep plus the trip to the fulfillment row, and the lower the lane the longer that trip. A lanes solver cannot walk less than that. The best score on the leaderboard is about 25,000, which leaves 59 robot-timesteps per order for everything that is not a pick. Nobody gets there by sweeping a lane per order. That is why the next attempt throws the lanes out ("a comb instead of lanes", below).

### Checked against numbers we already had: placing SKUs that go together

While brainstorming narrower lanes, sinback proposed crunching the order list to place SKUs that are ordered together next to each other, so that a robot could grab both from one spot. Two parts of that needed correcting, and one part was already measured.

- **A robot can't take two items in one timestep.** The rules allow one action per robot per timestep, and a pick takes one item. What a lane one cell wide would give is one *standing cell* touching two pallets, above and below. That saves moves, not picks.
- **The orders have no SKUs that go together.** We had looked for exactly this when first studying the worklist. Consecutive orders overlap as much as random pairs of orders do (a Jaccard similarity of 0.312 either way). For pairs of SKUs that each appear in more than 40 orders, how often they appear together ranges from 0.70 to 1.46 times what chance predicts, with a standard deviation of 0.08. The only structure is popularity: some SKUs are in nearly every order.
- **And in a lane crossed end to end, which SKUs share a column doesn't change the distance.** Pairing would reduce the number of stops, and in a one-cell-wide lane a stop costs nothing beyond its picks.

So we didn't pursue it. The row lean worked for a different reason: it reduced switching between a lane's two rows, which is a cost that a one-cell-wide lane doesn't have at all.

### Changing our minds about swaps

From the start (milestone 2) we had refused to use the referee's validator gaps, "in the spirit of the instructions' closing line: Play fair." One of the gaps is the head-on swap: two robots trading cells, passing through each other. Our planner made swaps impossible by only letting a robot enter a cell that was empty both before and after its move.

While working on one-cell-wide lanes, sinback reversed that for swaps. The reasoning, in sinback's words: the ban came "from an earlier design phase because it felt right", it isn't clear whether the referee's behaviour is a bug or intended, and the goal now is leaderboard position. The other two gaps stay off limits. In exchange for using the leniency, we keep a record: `SUBMISSIONS.md` lists every uploaded file with its count of head-on swaps, and sinback will tell Tutor Intelligence which submissions used them.

What changed in the code:

- The planner has a switch, `Tuning.swaps`, off by default. With it on, a robot's body may enter a cell another robot's body leaves in the same timestep.
- `fleet.analysis.passes` counts, from the solution file alone, both follows (a robot stepping into a cell another is leaving for elsewhere, which the rules allow) and head-on swaps (the gap).
- The simulator stays strict by default but takes `allow_swaps`, so it can still cross-check a solution that swaps. A swap involving a pallet is still an error.

Two things we learned doing it. First, we had described our own planner wrongly: it never forbade following, only head-on swaps. The counter found 145 follows in a solution we had believed contained none. They arise when a robot that plans later steps out of a cell just before an earlier-planned robot arrives, and they are legal. Second, swaps buy nothing in the current design (37,784 with them and 37,755 without, over four seeds), because no two robots ever need to pass in a one-cell space. They are an enabler for narrow lanes, where a second robot in a lane has no other way past.

### Ideas we set aside, and why

- **Deep learning.** The problem is small, fully known and deterministic, with an exact simulator. A learned policy would spend enormous compute rediscovering what the layout encodes, and couldn't be checked by reading it. Search over a handful of numbers is the sane version.
- **Brute-force submissions to the leaderboard.** We have the referee's own code locally. Trying things there is free and isn't spam.
- **Using the referee's swap gap, at first.** It wouldn't have helped a robot too wide for a corridor, which was the question then. We later allowed it for narrow lanes; see "Changing our minds about swaps".
- **Widening the top corridors** so top-row pallets could travel three at a time. The top row serves one lane and needs the fewest refills (about 28 of 269), and the runner was no longer the bottleneck.
- **A tanker for the busiest SKUs, a fourth pallet per refill trip, and refills planned around a fixed order sequence.** See "The tanker we didn't build": refilling is now worth 3% in total.
- **Pickers carrying the busiest pallets with them.** It would need four copies of each such SKU, and the busiest have three.
- **Rewriting the solver in Rust.** Not yet; see above.
- **Placing SKUs that are ordered together side by side.** The orders have no such pairs; see above.
- **An ASCII visualizer.** Dropped earlier; this milestone was debugged with state dumps, action counts and the referee.

### Where this leaves us

At 37,106, five robots spend 185,530 robot-timesteps to do 65,506 picks and fulfills: 35% of the fleet's time is useful work, up from 25% at 52,986. All five robots are busy nearly all the time. What remains is walking and refilling.

The last four uploads moved us from #86 to #28. The best score we can see on the board is 39,964, so 37,106 would move us up again; sinback's bar for the next upload is about 35,000. We estimate two-cell lanes are close to their limit. One-cell lanes have a measured bound near 31,200 and, so far, a real score about 1,200 worse than the design they were meant to replace. That is discouraging, and this entry says so. The honest summary is that the bound is real, the refilling in front of it is not yet cheap enough, and we know which piece to try next.

### What we'd tell ourselves at the start

- **Measure before estimating.** Three estimates in this milestone were off by 10 to 20%. The measuring script took an hour and has guided every change since.
- **The referee finds what review doesn't.** Every real bug was caught by a rejected timestep with a robot, a cell and a rule in the message.
- **Deadlocks are the cost of every coordination change.** They don't show up in tests of the parts, only in the full run. Make the full run fast and keep it in the test suite.
- **Speed is a feature of the solver.** At 70 seconds a run we tried things one at a time. At 19 we can search.
- **Bound it before you build it.** Two minutes on a doctored worklist cancelled the tanker and pointed at the floater, which was worth twice what a perfect tanker could have been.
- **A bound says what is there, not that you can reach it.** The tanker's bound told us not to build. The narrow lanes' bound told us to build, and a day later the build is still behind. Both bounds were right.
- **Ask for the number.** sinback's scoot idea lost by 1%, the mixed-width idea lost by more, and the passing worry turned out small. Each took minutes to hours to measure and each taught us something the reasoning had missed, including a refactor estimate that was several times too long.
- **A persistent feeling is data.** sinback kept saying a dedicated refiller felt wrong. It took an experiment to show why, but the feeling was pointing at the largest waste left in the design.

## Interlude: what makes a good seed

Our best score, 37,106, came from a tuning search that also chose a random seed. We ran the same solver on seeds 1 to 100 to see what a good run does differently ([`docs/analysis/01-what-makes-a-good-seed.md`](docs/analysis/01-what-makes-a-good-seed.md)). The 100 scores run from 37,474 to 38,511 with a mean of 37,912, so seed 471 is 3.6 standard deviations below the mean, partly because the rest of the tuning was searched with it. Each run's score splits exactly into setup, the pickers' time per order times their orders, and the ragged finish. Using that split, the 784 timesteps between the best ten and the worst ten come mostly from backtracking within a sweep and from idle waits, then from lanes finishing unevenly. Setup, lane balance, row switches and corridor moves don't differ at all. The lesson: break the score into parts that must add up before reading correlations, because a correlation with "time per order" is nearly true by construction and says nothing about where to look.

## Interlude: where the pickers wait

Issue sinback/atoms-not-electrons#31 asked which pallets the pickers wait for and walk back to. We added a log of every stop a picker skips (off by default; the run is byte-identical with it on) and blamed each idle timestep and backtracking move on a pallet. The full write-up is `docs/analysis/02-what-pickers-wait-for.md`. Three things surprised us:

- **`fleet.analysis.lanes.measure` counts one move per order as backtracking that isn't.** It measures an order's spread from the first move's destination, not from where the robot started. Real backtracking is 3.1 per order, not 4.1.
- **Backtracking is concentrated, but not because of stock.** Six pallets cause half of it, all of them busy SKUs at the lane ends, and the usual reason is a standing cell the runner has booked.
- **Half of the idle time is waiting planned into routes,** which no log of skipped stops sees. We only found it because the first attribution left half the idle time unexplained.

Idle time and backtracking together are worth at most 3.7% of the run. Walking is still the larger target. This fits the seed interlude above: backtracking and idle are what vary most between seeds, yet the whole gap between the best and worst ten seeds is 784 timesteps, about 2% of a 37,912 mean.

## Interlude: the refills, audited

We asked how much capacity the refill runner throws away and how long pallets are gone (sinback/atoms-not-electrons#32). A log the solver writes but never reads (the solution file stays byte-for-byte the same) records every refill, and each logged stock was checked against the pick lines in the solution file. In the 37,106 run, pallets were taken holding 26.2 pallet-loads in all, mostly on companions, and were away 91 timesteps at the median; only 3 of 271 had left a picker short. Rerunning with other thresholds over five seeds moved the score by less than the seed noise, while dropping companions altogether cost 4,250. The thresholds are already near the bottom of a flat valley. The one surprise: more of the refills above the theoretical minimum come from pallets refilled late and never drained than from stock thrown back early. The full write-up is [`docs/analysis/03-refill-audit.md`](docs/analysis/03-refill-audit.md). Like the two interludes above, it points away from refilling and pickers' waits and back towards walking.

## Interlude: a comb instead of lanes, bounded before building

With the lanes near their ceiling, sinback asked a fresh agent for a wildly different design, then for a doctored bound on the most promising one. The reasoning started from one number: an order has 36.7 different SKUs out of 100 and no SKU is rare, so every order must pass nearly every SKU, and a robot in a one-cell corridor passes two pallets a move. The walk has a floor near 50 moves. The lanes' pickers walk 88. The difference is the lanes' shape: row switches, trips to the fulfillment row, backtracking.

The design is a comb: pallet columns hanging from the top with one-cell corridors between, one U per order, one-way traffic so nobody owns a corridor. The SKUs that need refilling get corridors of their own with a service lane behind the walls, which is the lesson from our one-cell lanes (never put a pallet that needs refilling somewhere narrow) applied to the whole floor plan. The full write-up is [`docs/analysis/04-comb-bound.md`](docs/analysis/04-comb-bound.md).

The toy ([`fleet/analysis/comb_toy.py`](https://github.com/sinback/atoms-not-electrons/blob/07cd72ad21d8cc0d07493e723b12db901606eb46/fleet/analysis/comb_toy.py), on `feat/multi-haul`) writes a doctored worklist and a solution the referee accepts: **27,348** with pallets in place and nothing running out, where the lanes do about 33,000 of comparable work. With real capacities and refills charged in robot time it is 30,779, on a deliberately crude refill rule.

What we'd pass on:

- **The first run was worse than the lanes.** Without a traffic rule the robots met head-on and spent up to 166 timesteps an order. The geometry was as predicted; the estimate had simply assumed away traffic. One-way routes brought waiting down to one timestep an order.
- **A bug pointed at the better layout.** A test run on 150 orders walked 8 fewer moves an order than the full run. It had computed the refill SKUs from those 150 orders, found almost none, and so built a comb with no separate refill aisle. That showed the aisle's detours were the cost, and led to turning the refill aisle on its side.
- **Every column of floor is a move per order,** because every order crosses the comb. Compacting the plan from 26 columns to 17 was worth 1,600.
- **Setup is not measured.** The estimate for a finished solver, 30,000 to 32,000, assumes setup costs about what the lanes' does.

**A day later: two rings.** Told that the best score on the board is about 25,000, sinback asked for a layout with a lower ceiling still. The comb's U was wide, and every order paid for the width twice. Two corridors three cells apart make a ring that one lap of which is one order; two such rings share a middle column that holds the single-pallet SKUs. Same toy, same doctoring, referee-checked: **25,687**, or 25,354 when a free robot chooses among the next four orders. Only 175 pallets stand, and the 65 spares are full pallets that save 65 trips to the bottom row. What the toy does badly here is refilling (its crude rule digs out 150 pallets where a count from the order list says about 35 are needed), so that is where a real build has to be careful. Details are at the end of [`docs/analysis/04-comb-bound.md`](docs/analysis/04-comb-bound.md).

## Interlude: a refill depot, a pretend refill row, and a tuning fitted to long trips

**Prompt (sinback):** carrying four pallets per refill trip had been tried and found clumsy, because the fourth has to be manoeuvred round at the bottom row. What if pallets that need a refill but aren't needed yet were taken down early, left at a depot on the open floor, and picked up as a fourth on a later trip? And would 3- or 4-cell lanes make the geometry easier? sinback doubted it would pay, and asked for a ceiling before any build, because another agent may work on a different side of refilling.

**What the idea can and can't save.** A robot with four pallets is three cells by three, so it only fits on the open floor below the shelf (y ≥ 13). Inside a two-cell lane a robot with three is already as big as the lane. So a depot or a fourth pallet can only cut the *floor* part of a trip: the drive from the bottom of the shelf to y=39 and back. Pulling each pallet out of its lane and putting it back costs the same however many ride together. [`fleet/analysis/refill_floor.py`](https://github.com/sinback/atoms-not-electrons/blob/2e37fb919330066e069f57cd16cfbf9f595d1333/fleet/analysis/refill_floor.py) (on `feat/rings`, like the rest of this interlude's experiments) splits every trip of the default run (36,096; 269 refills in 117 trips) that way:

| Trip served | Trips | Pallets | Floor steps per trip | Shelf steps per trip |
|---|---|---|---|---|
| row 0 | 31 | 31 | 54.8 | 39.5 |
| row 2 | 29 | 84 | 53.0 | 73.9 |
| rows 1 / 3 | 20 / 20 | 60 / 58 | 53.0 | 91.3 / 68.0 |
| row 4 (handled from the floor) | 11 | 30 | 88.5 | 0 |
| wall | 6 | 6 | 53.0 | 25.3 |
| all | 117 | 269 | 56.8 | 57.3 |

Floor driving is about 6,650 robot-timesteps in all. The surprise: 37 of the 117 trips carry one pallet (row 0 and the wall pallets, which never take companions). Arithmetic said more than half of what a fourth pallet could save comes from simply batching those single trips, which needs no fourth pallet.

**Wider lanes: ruled out on arithmetic.** In a 3-cell lane a picker needs two moves to switch rows, not one. At 14.1 switches per order and about 230 orders per picker, that is roughly +3,000 on the score, more than the whole floor-driving pool. A 4-cell lane is worse. We didn't run it.

**The pretend refill row.** The analogy that made it click: before designing a carpool to the grocery store, ask how much time you'd save if the store moved next door. `Tuning.refill_y` ([on `feat/rings`](https://github.com/sinback/atoms-not-electrons/commit/90d72cbc07dac49400b56feee8ef5fb789e54f76), not on `main`; default 39) makes the planner refill at a row nearer the shelf. Everything else stays real. The solutions it writes are not legal, and only the solver's own score is read. That bounds every "fewer or shorter floor drives" idea at once. Sixteen paired seeds (100–115, `fleet.analysis.lanes.paired`), in clock timesteps:

| Refill row | Drive per trip, about | Mean | Change (± standard error) |
|---|---|---|---|
| y=39 (real) | 53 | 36,410 | |
| y=30 | 35 | 35,927 | −484 (±74), 16 of 16 better |
| y=20 | 15 | 35,716 | −695 (±72), 16 of 16 better |

**The curve bent, and most of the bend was ours.** Shortening the drive saves robot time in a straight line, so −484 at y=30 predicted about −1,025 at y=20, not −695. Two explanations mattered for the other refill agent. If freed time is worth less the more of it robot 4 has, refill ideas share one shrinking pool and don't add up. If instead the tuning still assumed long trips, the bend is an artifact. We tested the second: a grid of `urgent` × `companion_below` at y=20 on 8 seeds (200–207), then the three best settings on 16 fresh seeds at both y=20 and y=39:

| Setting | At y=20, change (± standard error) | At y=39, change (± standard error) |
|---|---|---|
| `urgent` 0.0162, `companion_below` 0.65 | −485 (±50), 16 of 16 | +380 (±74), 2 of 16 |
| `urgent` 0.0162, `companion_below` 0.25 | −449 (±28), 16 of 16 | +317 (±74), 2 of 16 |
| `urgent` 0.0108 | −374 (±50), 15 of 16 | +739 (±68), 0 of 16 |

The same settings win at short trips and lose at real ones, so the default tuning is fitted to the long drive. That is no upload for the real solver. Every winner starts refills later, which makes sense when a pallet comes back sooner. Retuned, the pretend row at y=20 is worth about **−1,180**, already past the straight-line prediction. We didn't retune y=30, so whether any real bend remains is open.

**What we did not build or measure.** The depot itself, and "ghost seats" (refill extra pallets from any row for free, to bound the depot more tightly than the pretend row does). sinback stopped here: another agent is testing whether the lanes design itself can be beaten (the comb, above), and this layout looks close to its ceiling.

**Three tangents along the way, checked and closed.**

- *A small fifth lane for robot 4,* sized to its tenth of the orders. A robot can only fulfill a whole order, and orders are wide (36.7 SKUs on average, never fewer than 18). [`fleet/analysis/orders_within.py`](https://github.com/sinback/atoms-not-electrons/blob/2e37fb919330066e069f57cd16cfbf9f595d1333/fleet/analysis/orders_within.py): a lane stocked with the top 45 or 60 SKUs completes no order on its own, the top 75 completes 22, and the top 90 completes 164. A lane able to carry robot 4's share is a full lane, and there are no spare pallets to stock it. The prize it chased, robot 4 never colliding with a lane's owner, is capped by the measured ceiling for in-lane conflicts, about 430.
- *Robots taking breaks when floating would hurt more than help.* That fits the same 430 ceiling. "Wait once" already showed a short wait can win, but there is little left to win.
- *Two-pallet SKUs on the walls,* where every lane passes. The walls have six slots that every lane passes, and five are taken. There are 50 two-pallet SKUs. Shorter two-pallet rows wouldn't shorten the lanes either: the three-pallet rows lean left (columns 3–47) and the two-pallet rows lean right (7–56), so every lane spans 3–56 whatever their lengths.

**What it means for the bus stop above.** Its bound (about 2,100) and the gap build that lost were both measured with today's tuning, which this result says is fitted to long trips. A bus stop also makes trips quicker, so its bound is probably understated too, and part of the gap build's loss may be the trigger rather than the layout. We haven't measured either; the cheap check is the same `urgent` grid.

**Lessons.** A ceiling measured with a tuning fitted to the old design understates the ceiling, here by more than 40%. Judge a refill change with `urgent` retuned, or it will look worse than it is. And "the gain bends" is a claim about the instrument until the instrument has been retuned. The tools: [`Tuning.refill_y`](https://github.com/sinback/atoms-not-electrons/commit/90d72cbc07dac49400b56feee8ef5fb789e54f76) (experiment only), [`fleet/analysis/refill_floor.py`](https://github.com/sinback/atoms-not-electrons/blob/2e37fb919330066e069f57cd16cfbf9f595d1333/fleet/analysis/refill_floor.py), [`fleet/analysis/orders_within.py`](https://github.com/sinback/atoms-not-electrons/blob/2e37fb919330066e069f57cd16cfbf9f595d1333/fleet/analysis/orders_within.py) (all three kept on `feat/rings`), and `fleet.analysis.lanes.paired` with `--first-seed` for the fresh seeds.

## Interlude: the comb is set aside; one ring and two rings are next

A second question from sinback, whether fewer pallets could stand, had a short answer: 100 is the floor (every SKU is in at least 167 orders, so one copy of each must always be reachable), and a single ring stands exactly that. Its first toy score, 33,820, was the toy starving for resting cells. With spare cells it is 26,284 with 100 pallets standing, against 25,354 for two rings with 175. The comb was a useful step, since it is where the one-way rule, the resting cells and "width is walking" were learned, but it bounds 1,000 to 2,000 worse than either ring and stands more pallets, so we are not building it. One ring and two rings both stay in the running: one stands fewer pallets and leaves 140 full spares to swap in, two wait less. We don't expect to know which is better until both have real refilling.

The real solver has started, in `fleet/rings.py`, on the same bookings as the lanes (`fleet/bookings.py`). sinback's plan for it: pretend setup is free, get picking right, then pallet placement, then refilling, and only then setup, because every tuned setup aims at one concrete layout. Its first stage, picking with pallets already in place and nothing running out, matches the toy and passes the referee: 26,417 for one ring and 25,554 for two, in under ten seconds a run.

## Milestone 7: the first whole run round a ring (39,128)

`fleet/rings.py` now takes the real Big Order from its starting racks to its thousandth order with one ring (that one-ring version stays on `feat/rings`, at [`2e37fb9`](https://github.com/sinback/atoms-not-electrons/blob/2e37fb919330066e069f57cd16cfbf9f595d1333/fleet/rings.py); `main` keeps only the two rings it led to), and the referee accepts it at **39,128** with no head-on swaps. That is worse than the lanes' 36,096, and it is meant to be read as a starting point: setup is the plainest thing that works, one robot does nothing but refill, and nothing has been searched. With pallets in place and nothing running out, the same ring bounds at 26,417.

sinback set the order of work: pretend setup is free, get picking right, then refilling, and tune setup last, because a tuned setup aims at one concrete layout. Two things changed that plan slightly. sinback reads runs in the official testbench, which needs a file that starts from the real worklist, so a deliberately plain setup was written early (one pallet a trip, 172 pallets, done at 2,675). And we stopped pretending about stock as soon as we could, so that every file handed over is a real one.

What the ring taught us while it was being built:

- **With one copy of each SKU standing, a pallet that is away stops everyone.** So refilling never swaps in place. Each side of the ring keeps two empty slots; a full spare goes into one, the old pallet is picked down to nothing, and only then is it pulled out, refilled on the bottom row and parked as the next spare.
- **The stalls were all bookkeeping, and each had the same shape:** something waiting for a thing that could no longer happen. Slow SKUs sat doubled-up on every empty slot. A lot filled up and nothing could park. A SKU had two nearly empty pallets and no rule that gave up on either. Each time the run stopped at a round number of orders and a short state dump named the SKU.
- **Enclosed columns are replaced through their neighbours.** A pallet between the two corridors can't be pulled out directly. The runner sets the new pallet down beside the ring, pulls the outer pallet in the same row aside, walks through its slot into the corridor, pulls the old pallet across, pushes the new one in and puts the outer one back ([`Solver._dig`](https://github.com/sinback/atoms-not-electrons/blob/2e37fb919330066e069f57cd16cfbf9f595d1333/fleet/rings.py), in the one-ring solver). It happens 42 times in the run.
- **Single-pallet SKUs must not stand in an enclosed column** if they will run out: with no spare, the only way to refill one is to take it away and bring it back.
- **The referee found a rule our bookings didn't have.** One robot dragged a pallet out of a cell in the same timestep another robot dragged a pallet into it. The written rules allow that and the referee accepts both moves, but its index of pallets by cell forgets the one that arrived, and that pallet's next undock is rejected. `bookings.Chain` already stopped the second planner arriving; it did not stop the second planner leaving. `rings.RingChain` adds that, with a test; the lanes never met it and their code is unchanged. The note for Tutor Intelligence, with a six-line reproduction, is [`docs/notes/referee-loses-a-pallet.md`](docs/notes/referee-loses-a-pallet.md); sinback means to raise it once we are under 35,000.

What the 39,128 is made of, measured on earlier runs of the same code: setup about 2,700; four pickers where the bound assumed five; and a runner that is busy nearly all the time, making two trips for every pallet replaced and carrying one pallet on each. Those are the next three things to work on, in that order of size from the bottom up.

### Five pickers, and where the refill time went (36,882)

The first whole run kept one robot back to do nothing but refill. We tried to make that robot faster before giving it help, and learned that we were pushing on the wrong thing:

- **A sweep that didn't move.** We let the busiest SKUs stand twice, so an empty one could go to the bottom row and straight back; we made a trip that brings a spare also take a finished pallet down; we brought spares earlier and later. Nine staged runs landed between 35,387 and 36,245, which is the spread between any two runs. With four robots picking, the run was short of pickers, and no refill planning could change that.
- **Refill at the bottom of the lap.** Every robot passes the bottom of the ring once per order, a few cells from the floor the refill trips use. So all five now pick, and a robot fits one refill job in between its way down and its way up. It costs no walk to get there. A job may not touch a pallet the same lap still has to pick from. Staged, that took 35,500 to 34,437, and the pickers' waiting for stock nearly disappeared.
- **Finished pallets wait for a lift.** A pallet that is picked empty used to get a trip of its own. Unless it holds its side's last empty slot, it now waits for the trip that next brings a spare to that side. Staged: 33,930.

The whole run from the real worklist is now **36,882**, referee-checked, no head-on swaps. Of that, about 2,750 is the plain setup. The refill work is still the largest thing that isn't picking or walking the ring: 393 laps carried a job, and each was about 75 timesteps longer for it. An enclosed pallet costs the most to replace, about 110 timesteps, 50 times.

### Two rings side by side (35,703): the first ring run to beat the lanes

sinback asked for a first two-ring file soon, and turned down the easy version. Two rings on opposite edges of the warehouse would each fit without touching a rack, but five robots can't split 2.5 and 2.5, and a robot that changes ring would walk the width of the floor. They had to stand together.

So the two rings stand side by side on the east side, three cells apart. The gap is service floor, so all four outer columns have open floor beside them. Ring A stands every SKU. Ring B stands every SKU that has a second pallet, and a third pallet of five busy ones in the slots left over. 200 pallets stand, and nothing is spare.

- **Refilling is simpler than with one ring.** There is another pallet of nearly everything in the other ring, so a low pallet is taken to the bottom row and brought straight back, by whichever robot is at the bottom of its lap. No spares, no empty slots to manage. An enclosed pallet comes out through the outer slot in its row, as before, but only 27 times in the run.
- **The single-pallet SKUs unbalance it.** They can only stand in ring A, so every order that needs one is picked there, about two orders in three, whatever ring B holds. The first rule for when to refill looked at a SKU's stock across both rings, and the run stopped at 495 orders with ring A's pallet empty and ring B's full. Ring A's pallets are now judged on their own, and a pallet that an unplannable order is short of is refilled whatever the totals say.
- **Setup had to learn about the rack.** The rings stand where the last rack is. A pallet in that rack can only be pulled out across cells where ring A's outer columns go, so once those were filled the rest of the rack was walled in, and setup stopped with 58 pallets to go. Now nothing else moves until that rack is clear; a pallet whose slot isn't ready waits in a row below the racks.

The whole run from the real worklist: **35,703**, referee-checked, no head-on swaps. That is the first ring result below the lanes' 36,096, and it carries a setup of 3,965, more than twice the lanes'. With setup already done, two rings finish in 31,685 and one ring in 33,930.

### The singles move to the top of the gap (35,505)

sinback asked why the single-pallet SKUs all stood in ring A, and whether three and two would be fairer. Counting the orders answered it: with every single in ring A, 752 orders can only be picked there and none need both rings; put the best two in ring B and 252 orders need a single from each ring, which means a lap of both. So splitting them is worse. What works is standing them where both rings pass.

Every lap starts and ends on the row above the rings, and the top of the gap is on that row between ring A's way out and ring B's way in. Four singles stand there now: two in the gap's outer cells and two on the fulfillment row itself, over them (the referee accepts a pallet on row 0, and we checked before relying on it). The gap's middle column stays clear, because it is their only way down to the bottom row, and that is why there are four and not five: whatever stood in the middle would wall in its neighbours. The least ordered single (in 192 orders) stays in ring A. sinback's question about whether refilling them was a real worry had a short answer: all five need it, six trips in the whole run.

It did what it was meant to and was worth less than we both guessed. The orders now split 471 to 529 between the rings where they had split 635 to 365, replacements from enclosed columns fell from 27 to 10, and robots wait less. But an order that needs a single walks a few cells along the top row to reach it, about two and a half moves an order on average, which gives most of the gain back. With setup done the run went from 31,685 to 31,591. The whole run from the real worklist is **35,505**, referee-checked.

We also checked an idea before building it: the rack under ring A stands exactly on its two enclosed columns, so its 28 pallets could simply be declared ring A's. Half of them are SKUs the layout wants there anyway. The other half include the second and fifth busiest SKUs in the order, and leaving them enclosed would add about 45 of the dearest kind of refill, roughly 585 timesteps, to save about 400 of setup. sinback's rule for it: a pallet that already stands where the tuned layout wants it should stay, and a layout should never be bent to save setup.

### Known gap: one slot in each ring that can never be refilled

This is written down so that we can say it plainly to Tutor Intelligence. The two-ring solution completes the Big Order, and it would not complete an order list that went on for ever.

- **What:** in each ring, the enclosed slot in the third row from the top, in the column nearer the gap, can't be refilled. (Cells (46, 4) and (54, 4) with the rings where they stand now.)
- **Why:** an enclosed pallet comes out through the outer slot in its row, and the outer pallet has to be set down on the floor while that happens. Beside the gap, the only floor is the gap itself, and at the top of the gap stand the single-pallet SKUs. For that one row there is nowhere to put the outer pallet that isn't either a single's cell or in the way of the pallet coming out.
- **Why the Big Order still completes:** each column is sorted with its calmest SKUs at the top, so those two slots hold SKUs whose pallet lasts the whole run. Nothing checks that. If the orders were different, or more numerous, the pallet would empty and every order needing that SKU from that ring would wait for ever; the other ring's pallet would cover only until it emptied too.
- **Also given up:** the top slot of each outer column that faces the gap is left empty, because a robot can't stand beside it once a single stands there. That costs two slots and nothing else.
- **How we found it:** a test that shrinks pallet capacities to force many refills stalled on exactly this slot. The full run had never needed it.
- **What would close it:** set the outer pallet down below its row, and bring the enclosed pallet out and back before fetching it; or keep the gap's top row clear and stand the singles only on row 0. Neither is built.

### A caution about the numbers in this milestone

Several of the changes above were first reported from one run each, and some of the differences are a few hundred timesteps or less. One run proves nothing at that size: the order the orders are offered in moves a score by hundreds on its own. `fleet/analysis/rings/paired.py` now runs any two settings on the same seeds and prints the difference with its standard error, and changes are judged by that. Where a figure above has since been checked that way, the checked figure is given alongside.

### Setup for two rings, two pallets a trip (2,430)

sinback's order of work put setup last, and by now it was the largest thing left: 4,155 timesteps of a 35,505 run, one pallet a trip, with the rack under the rings carried across the warehouse to wait and then carried back.

A robot in a ring corridor has a column of slots on each side of it. So it can drive in holding one pallet on its west side and one on its east, and set both down. Every one of the eight columns can be filled that way. A corridor is worked from both ends at once: from the top it fills from the middle upwards, from the bottom from the middle downwards, so a pallet never has to pass one that is already standing. And the rack under the rings is moved three cells, to the floor beside ring A or into the gap, each pallet set down held from the side it will be picked up from again.

- **First attempt: 3,361, and only 37 trips carried two.** A slot west of its corridor needs a robot holding the pallet on its west side, which is how a pallet from the east face of a rack comes out; 58 of 198 pallets faced the wrong way for their slot. A pallet can be turned round in the open rows, but not by a robot that is holding a second one.
- **Which column a SKU stands in is arbitrary, so setup chooses it.** Picking doesn't care whether a SKU is on the west or east side of its corridor. Sharing each pair of columns by which way the SKU's pallets already face leaves 2 of 198 facing wrong. 98 trips now carry two, and setup ends at 2,430.

This is the kind of thing sinback meant by tuning the layout for picking first and letting setup use whatever freedom is left: the column choice costs picking nothing.

The whole run from the real worklist is **34,189**, referee-checked, no head-on swaps. That is one run. On 32 seeds with setup already done, the solver's scores have a standard deviation of about 140. Two single runs then differ by about 140 × √2 ≈ 200 from seed noise alone, so a difference of a few hundred between single runs means nothing. The same 32 seeds put the singles at the top of the gap 61 ahead of all singles in ring A, with a standard error of 35: weak evidence of a small gain, not the "balanced the rings" result this entry first suggested.

### The rings one column closer (mean 33,856 over 24 seeds)

sinback asked why nothing stood on the middle column of the gap between the rings, and proposed making the gap two cells wide instead of three. There was no good reason for three. It had been chosen so that a robot in the middle could carry a pallet from each ring at once, which was never built, and so that the two sides could be served independently, which they rarely need to be.

With two cells, each ring's outer column is still served from the gap; the two sides use the same two columns in turn, and the bookings already stop two robots being in there at once (the second simply doesn't plan that job on that lap, so no new rule was needed). What it costs is places for the single-pallet SKUs: each of the gap's two columns is one single's way down to the bottom row, so two stand there, not four, and three go back to ring A.

Judged the way we now judge everything, on the same 24 seeds, whole runs from the real worklist:

| Gap | Mean | Standard deviation | Best |
|---|---|---|---|
| Three cells | 34,100 | 108 | 33,855 |
| Two cells | 33,856 | 150 | 33,559 |

Two cells is better by 244 with a standard error of 31. Setup is slower by about 170 on the one run we looked at (the gap can no longer hold the pallets cleared from under the rings, so they wait east of ring B), and the rings are less evenly loaded (601 orders to 399 on that run), and it still wins: every lap that changes ring, and every haul to ring B, is a column shorter.

The other way to close the gap, moving ring A east and leaving ring B alone, is the same shape one column over, so picking should not tell them apart. Its setup stalls as written, for want of three free columns where cleared pallets can wait, and we have not fixed that.

The ring solver also now meets the checkpoint search's contract (`fleet/checkpoint.py`, written for the lanes): a run can be stopped and carried on, a snapshot restored and replayed exactly, and one decision made differently from a chosen timestep. `fleet/improve_rings.py` drives it, for a whole run or for setup alone.

**After the checkpoint search, the same answer.** Eight minutes of search on the best seed of each: two cells went from 33,559 to **33,396** (three nudges, all "take the second-best order" late in the run), three cells from 33,855 to 33,627. The gap between them is 231, much as before. The 33,396 plan replays byte for byte and the referee accepts it. Two cells is now the default. The plan: `[[25537, ["rank", 1]], [28518, ["rank", 1]], [32059, ["rank", 3]]]`.

### Settling the shape before tuning anything on top of it

sinback's plan for the last stretch: be sure the rings are in the right place and the right height, then tune setup against exactly that shape, then freeze setup and search everything else. Each question below was answered on paired seeds, whole runs from the real worklist.

| Question | Answer | Evidence |
|---|---|---|
| Columns of 26 slots, with more SKUs standing twice? | No | worse by 779 (standard error 66, 8 pairs) |
| The rings one column further east? | Yes | better by 60 (standard error 27, 48 pairs) |
| One column west? | Not answered | setup stalls there on every seed, and we left it: the trend points east |
| The rings mirrored to the west edge? | Not tried | they would stand on two racks, not one: the racks are not placed symmetrically |

- **Twenty-five slots is also the fewest a column can have:** a ring has to hold every SKU that both rings need. So height had only one direction to go, and it was worse both ways round: a longer lap, and more pallets to haul.
- **Position is a setup question.** With setup already done, the same two positions differed by 61 with a standard error of 36, the other way. Sliding the rings sideways changes nothing a robot does inside one. What it changes is which racks are in the way and how far the pallets travel.
- **Moving east needed one fix.** There is no strip of three free columns beside the rings there for the east-facing pallets cleared from under them, and the first place we parked them was the column a robot stands in to reach the next rack. They now wait three apart on the open rows below the racks.
- **sinback thought position and height were intertwined; we thought mostly not.** Height was so decisively worse that the cross-check we had planned was not run. That is a gap in the argument, small given a difference of 779.

**Setup, searched alone.** `Tuning.setup_only` stops a run when setup is done and scores it by when the last haul ends, so a search of setup pays only for setup. Twelve minutes of checkpoint search took it from 2,548 to 2,462 and then kept nothing for two rounds running. Setup does not depend on the order the orders are offered in, so one plan serves every seed. Carried over to whole runs it is ahead by 39 with a standard error of 25 over 64 seeds: about what 86 timesteps of setup should give, and not established.

### The number we stop at for now: 33,190

Sixty-four seeds of the settled shape, then twenty minutes of checkpoint search, in five rounds, on the best seed with the default setup and on the best with the searched setup plan:

| Start | After the search | Nudges |
|---|---|---|
| Seed 11, default setup: 33,366 | **33,190** | 8 |
| Seed 17, searched setup plan: 33,442 | 33,277 | 10 |

The 33,190 run replays byte for byte from its plan, both referee engines accept it, and it has no head-on swaps. Its plan is `Tuning(rings=2, seed=11, nudges=...)` with `[[26229, ["nap", 1, 13]], [29444, ["rank", 2]], [30300, ["nap", 3, 2]], [31791, ["rank", 1]], [32185, ["rank", 3]], [32429, ["rank", 1]], [32802, ["rank", 1]], [32817, ["rank", 3]]]`.

Things worth noticing in that:

- **Every nudge kept is in the last fifth of the run.** The search tries late moments more often, because they are cheaper, and an early change has to survive everything after it. Both searches had nearly stopped finding anything by the fourth round.
- **The searched setup plan did not produce the best run.** It is better on average by a margin we could not establish, and the best seed without it was simply a better seed. Choosing a seed and then polishing it is worth several times what the setup plan is.
- **Where the solver stands without any luck:** the mean of 64 seeds is 33,803, with a standard deviation of 148. The lanes, tuned for two days, ended at 35,985.

## Telling reviewers which files not to read

PR #18 added 44 generated pictures and a test file that was far easier to check through those pictures than by reading it. The review showed that "don't read this" comes in kinds, and each needs its own mark:

- **Generated** (`docs/rules/**`): nobody reads it. `.gitattributes` folds its diff on GitHub, and CI reruns the generator and fails on any difference, so skipping it is backed by a check. We confirmed in GitHub Linguist's docs that `linguist-generated` files are "suppressed in diffs"; we had only remembered that before.
- **Checked through an artifact** (`tests/test_sim_rules.py`): written by hand, so "generated" would be a lie. It gets its own label, "check it with X instead".
- **Read closely** (`tests/test_sim_differential.py`, `tests/test_sim_world.py`): a map that only lists what to skip is half a map.

The marking lives in one checked-in file, `.github/review-map.toml`, and tools render it: a small script sorts a PR's changed files into the tiers, and a workflow keeps one sticky comment up to date. Tests check the real map against the repository, so a renamed file can't leave it stale.

We left out Reviewable and Graphite: they would read this marking, not replace it, and they are a bigger ask of the team.

## Letting a git sync through the lock (#17)

The session lock froze protected files with whatever they held at session start, so once `main` gained a new pin, a running session couldn't check it out. It went wrong more quietly than we expected. Testing as root, we saw `git checkout` print "unable to unlink old" and still exit 0: it moved HEAD and left the old file behind, looking like a local edit.

sinback chose the design: lift `chattr +i` only around a git sync, then relock afterwards. We kept the window as narrow as we could:

- It opens only for a git command that runs on its own.
- Only the protected files that differ between HEAD and the target are unlocked, which is usually none.
- The relock hook warns if any protected content never appeared on `origin/main`.

Reading Claude Code's hooks docs, rather than relying on memory, changed the design twice:

- **No post-tool event fires after a permission denial or an Esc.** So every Bash `PreToolUse` relocks first, to clean up after a sync that never got its post-tool event.
- **`settings.json` is strict JSON.** The hook notes went into `.claude/README.md` instead.

One race is left: a tool call running in parallel with the sync could write a protected file while it's unlocked. Like a team would, we wrote it down (a comment in `guardrails/sync.py`, plus backlog issue #54) rather than build around it now.
