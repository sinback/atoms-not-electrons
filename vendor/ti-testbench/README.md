# Reference validator: the official testbench's rules engine

The testbench at <https://www.atomsnotelectrons.com/submit> scores solutions **entirely in the browser**. Its rules live in a handful of pure JavaScript functions inside the page's bundle. That makes them the most precise statement of the rules we have, more precise than `PROJECT_INSTRUCTIONS.md`. This directory brings them into the repo so we can score solutions locally and test our own simulator against the real referee.

> **Provenance and rights.** All rights to the original code belong to Tutor Intelligence. It's included only so we can validate our own solutions locally, exactly as the testbench does, and it will be removed on request. The source deployment, bundle hash and exact character offsets are recorded in the header of `original.mjs`. Running it never contacts their server.

## Files

| File | What it is |
|---|---|
| `original.mjs` | The verbatim minified slices (simulation + worklist parser), byte for byte, plus the four grid constants they import and an export line. **Protected** like the problem statement: it's pinned in `.github/protected-files.sha256`, so every guardrail layer applies (see the main README, "Guardrails"). A test also re-hashes its slices against the header. |
| `testbench.mjs` | Our hand-written readable port: the same logic with real names and comments. Read this one. |
| `testbench.test.mjs` | Proves the port is equivalent to the original, and pins the behaviors below. |
| `cli.mjs` | Scores a solution file locally. |
| `batch.mjs` | One long-lived process for differential tests: a JSON request per line in, the referee's verdict and final state out (used by `tests/test_sim_differential.py`). |
| `verify_original.mjs` | Checks that the live testbench still serves the code we vendored (see "Upstream drift" below). |

No npm dependencies: everything uses Node's standard library (Node 20+).

### License

This directory mixes third-party material with our own work. The repository's [`LICENSE`](../../LICENSE) applies as follows:

| File | Status under `LICENSE` |
|---|---|
| `original.mjs` | **Third-party (section 1b).** Copied verbatim from code publicly served at atomsnotelectrons.com. All rights belong to Tutor Intelligence; no claim is made to it. |
| `testbench.mjs` | **Derived from third-party code (section 1b).** A readable port of `original.mjs`, written in this repository. No claim is made to the logic it reproduces. |
| `testbench.test.mjs`, `cli.mjs`, `batch.mjs`, `verify_original.mjs`, `verify_original.test.mjs`, `README.md` | Our own work (the "Work" in `LICENSE`), covered by its terms. |

```bash
node vendor/ti-testbench/cli.mjs solution.txt                     # against worklists/BIG_ORDER.txt
node vendor/ti-testbench/cli.mjs solution.txt other_worklist.txt --engine readable
node --test vendor/ti-testbench/*.test.mjs                        # ~30 s
```

The CLI prints `{completed, score, error, fulfilledOrders, totalOrders, actions}` and exits 0 only if every order is fulfilled.

## Upstream drift

Tutor Intelligence can update the testbench whenever they like, so we check daily that it still serves the code we vendored. `verify_original.mjs` compares the live page and bundle with everything `original.mjs`'s header records: deployment ID, bundle path, bundle SHA-256, and each slice's offsets and SHA-256.

```bash
node vendor/ti-testbench/verify_original.mjs                    # live: two GETs (the page and one script)
node vendor/ti-testbench/verify_original.mjs --bundle FILE      # check a bundle you downloaded yourself
```

It exits 0 if nothing changed, 1 if something did, and 2 if it couldn't check. The `upstream-drift` workflow runs it once a day (and on demand from the Actions tab). It **never runs on pull requests and isn't a required check**, so an upstream change can't block a merge. On drift, the run fails (so GitHub notifies us) and it opens an issue titled "Upstream testbench changed: re-check vendor/ti-testbench", or quietly updates the one already open, with the report.

To verify by hand without the script: download `https://www.atomsnotelectrons.com/_next/static/chunks/59c0c5a573f2ee65.js`, compare its `sha256sum` with the header, and check that the text at each recorded slice offset appears verbatim in `original.mjs`. (The HTML page itself only *references* this script; the rules live in the script.)

## How we know the readable port is right

A hand translation of minified code can't be trusted by reading it, so `testbench.test.mjs` checks it against the original:

- **Equivalence:** both engines parse 3,000 fuzzed worklists and 3,000 fuzzed solution files, then run 400 random multi-robot warehouses timestep by timestep. Thousands of timesteps are accepted and thousands rejected, and over 200 of the accepted ones have robots dragging docked pallets. Every result must match exactly: errors, scores, final states and, on some runs, every intermediate state.
- **Mutation checks:** we planted behavior-changing bugs in the port (wrong refill row, a changed error message, moves applied before picks, a skipped collision check, a `continue` turned into `return null`). Each one fails the suite. Two of them slipped through at first, which led us to make the scenario generator state-aware and add targeted tests. (Swapping the pick and dock phases is *not* detected, correctly: those phases touch disjoint state, so their order can't change any outcome.)

## The rules as the referee actually enforces them

Things `PROJECT_INSTRUCTIONS.md` doesn't spell out. Each is pinned by a test that runs against both engines.

**Solution files**
- Blank lines and lines starting with `#` are ignored. "Line" numbers in error messages count only the remaining lines.
- Timesteps must be **non-decreasing** (`SB3`); several lines per timestep are fine, but one action per robot per timestep (`SB5`).
- Fields are read with JavaScript's `parseInt`, which is lenient: `12abc` reads as 12, and fields after the fifth are ignored. Action names are case-insensitive.
- Actions after the timestep that fulfills the last order are **never checked**.

**Each timestep**
1. Every action is checked against the state at the **start** of the timestep. Other robots' actions in the same timestep haven't happened yet.
2. Then conflicts between robots are checked: two robots moving into one cell (`Y`), moving into a robot that isn't moving (`Z`), two robots docking one pallet (`X`), picks exceeding a pallet's stock (`AC`), and where dragged pallets land (`F`, `G`, `H`).
3. Actions apply in a fixed order: **undock → pick → dock → move → fulfill**.
4. Finally, every robot standing on `y=39` refills **all** its docked pallets, including one docked in this same timestep.

**Score:** the index of the timestep in which the last order is fulfilled, plus 1 (timestep 0 is the first). Anything incomplete or invalid scores −1.

**Movement and docking**
- A robot may move into a cell being vacated in the same timestep: **trains** of robots work.
- A robot may move into its own docked pallet's cell (pushing it). Docked pallets keep their offset from the robot.
- At most 4 docked pallets. Its check (error S) can never fire, though: a docked pallet keeps its offset, so 4 of them fill every adjacent cell, and any dock target is then the robot's own pallet, which fails error Q first. Undocking doesn't check adjacency (a docked pallet always is adjacent).
- A robot may pick from any adjacent pallet, including one docked to another robot. A pallet being dragged away in the same timestep is picked at its start-of-timestep cell.

**Robots and orders**
- Robot storage is **unlimited**.
- `fulfill` ignores its coordinates and completes the **first** unfulfilled order, in file order, whose items exactly match the robot's storage.
- If two robots fulfill identical orders in one timestep and only one such order remains, both pass validation (each is checked against the start-of-timestep state), but the second fulfill silently does nothing: its storage isn't cleared and its timestep is wasted. Our simulator rejects this as `FULFILL_ORDER_TAKEN`.

**Worklists** (its parser is more lenient than ours in `src/warehouse/parser.py`)
- Blank lines and `#` lines are dropped everywhere, so blank lines inside the worklist are accepted, and "line" numbers count only the remaining lines.
- No check that pallets start outside the zone rows, or that every ordered SKU has a pallet. Content after the last order is ignored.

## Validator gaps (confirmed)

The README's rule 4 says no two entities may occupy the same cell, and "target must be empty". The validator misses three cases, each confirmed by a test (`GAP: ...`) that both engines accept:

1. **Head-on swaps:** two adjacent robots trade cells, passing through each other. Only "moving into a stationary robot" is checked, so a robot moving into a cell its neighbor is leaving passes, even in the opposite direction.
2. **Two docked pallets land in the same empty cell:** dragged pallets are checked against pallets' *current* positions, not against each other's destinations. **This one corrupts the referee's own state.** It finds pallets through a map with one entry per cell, so the pallet stored later hides the other. A pick there reaches only the later pallet's SKU, and the hidden pallet's robot can't undock it (error V). Once the other pallet is dragged away, the hidden one is missing from the map: robots can walk onto it, and picks and undocks there fail (errors K and U).
3. **A robot and another robot's dragged pallet land in the same cell:** robot destinations and dragged-pallet destinations are never compared. Robots and pallets are looked up separately, so nothing is corrupted, but the overlap can outlast the timestep: the pallet's robot can undock it right under the other robot.

Entering a cell *is* checked, but only against what stands there at the start of the timestep (errors E, G, H and Z); destinations are compared only between two robots (error Y). Each consequence above is pinned by a `GAP consequence:` test.

A fourth gap is of a different kind, and harmless: **`undock` accepts some targets outside the grid.** Cells are looked up by the single number `100*y + x`, and an undock's target is never bounds-checked, so `undock 111 19` finds the pallet at `(11, 20)` (both give 2011) and undocks it. Every other action is bounds- or adjacency-checked first. Our simulator rejects any off-grid undock as `UNDOCK_OFF_GRID`.

A fifth problem is the referee's own bookkeeping, not a missing check: **a dragged pallet that follows another out of its cell can be lost.** The referee allows a dragged pallet to enter a cell another robot's dragged pallet is leaving (error H exempts cells being vacated). But it applies moves one at a time, in the order the actions appear in the file, deleting each pallet's old cell from its lookup and adding the new one. If the arriving move comes first, the leaving move then deletes the arriving pallet's entry. Its position is still right, but lookups miss it: an `undock`, `pick` or `dock` on it fails (errors U, K, P), and robots and dragged pallets can move onto it. The loss lasts until the pallet's own robot moves again, which re-adds it. Our lanes solver's 35,985 run loses a pallet 11 times, harmlessly: each is moved again within two timesteps, before anything looks it up. `docs/notes/referee-loses-a-pallet.md` has the six-line reproduction; it's the same one-pallet-per-cell lookup that gap 2 corrupts. Our simulator tracks the same lost pallets (`World.lost`), so it gives the referee's verdict on every later action, and rejects moving onto a lost pallet as `ENTER_LOST_PALLET`.

<!-- TODO: a later PR turns off the no-swaps rule; when it lands, update this wording ("rejects all three"). -->
We will report these to Tutor Intelligence with our submission, and our initial submission won't rely on them, in the spirit of the instructions' closing line: "Play fair." Our own simulator (milestone 3) is stricter: it rejects all three, and it allows trains.
