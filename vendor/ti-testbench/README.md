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

Things `PROJECT_INSTRUCTIONS.md` doesn't spell out. Each is pinned by a test that runs against both engines. For what each of the referee's error codes checks, see "The referee's error codes" below.

**Solution files**
- Blank lines and lines starting with `#` are ignored. "Line" numbers in error messages count only the remaining lines.
- Timesteps must be **non-decreasing**; several lines per timestep are fine, but one action per robot per timestep.
- Fields are read with JavaScript's `parseInt`, which is lenient: `12abc` reads as 12, and fields after the fifth are ignored. Action names are case-insensitive.
- Actions after the timestep that fulfills the last order are **never checked**.

**Each timestep**
1. Every action is checked against the state at the **start** of the timestep. Other robots' actions in the same timestep haven't happened yet.
2. Then conflicts between robots are checked: where robots move, which pallets they dock, how much they pick, and where dragged pallets land. The first error found ends the run; "The referee's error codes" below gives the order the checks run in.
3. Actions apply in a fixed order: **undock → pick → dock → move → fulfill**.
4. Finally, every robot standing on `y=39` refills **all** its docked pallets, including one docked in this same timestep.

**Score:** the index of the timestep in which the last order is fulfilled, plus 1 (timestep 0 is the first). Anything incomplete or invalid scores −1.

**Movement and docking**
- A robot may move into a cell being vacated in the same timestep: **trains** of robots work.
- A robot may move into its own docked pallet's cell (pushing it). Docked pallets keep their offset from the robot.
- At most 4 docked pallets, though the referee's check for that can never fire (see `S` in the table below). Undocking doesn't check adjacency (a docked pallet always is adjacent).
- A robot may pick from any adjacent pallet, including one docked to another robot. A pallet being dragged away in the same timestep is picked at its start-of-timestep cell.

**Robots and orders**
- Robot storage is **unlimited**.
- `fulfill` ignores its coordinates and completes the **first** unfulfilled order, in file order, whose items exactly match the robot's storage.
- If two robots fulfill identical orders in one timestep and only one such order remains, both pass validation (each is checked against the start-of-timestep state), but the second fulfill silently does nothing: its storage isn't cleared and its timestep is wasted. Our simulator rejects this as `FULFILL_ORDER_TAKEN`.

**Worklists** (its parser is more lenient than ours in `src/warehouse/parser.py`)
- Blank lines and `#` lines are dropped everywhere, so blank lines inside the worklist are accepted, and "line" numbers count only the remaining lines.
- No check that pallets start outside the zone rows, or that every ordered SKU has a pallet. Content after the last order is ignored.

## The referee's error codes

Every check in the referee carries a code in its message (`error B: ...`). Here is every one, family by family. Each table is **sorted by code**, with a row for every code in the sequence that doesn't exist, and the order the referee actually *checks* them is given just above it. The first failing check ends the run.

- **Line** is where the code's message appears in the readable port, `testbench.mjs`. To regenerate the list:
  ```bash
  grep -n -oE "error (SB[0-9]+|WL[0-9]+|ST[0-9]+|[A-Z]{1,2}):" vendor/ti-testbench/testbench.mjs
  ```
- **Ours** names the matching check in our own code: a `SolutionError` class in `src/warehouse/errors.py` for solution files, and a `Rule` member in `src/warehouse/sim/rules.py` for timesteps (each `Rule` carries its referee code). Ours are stricter in places; the notes say where.
- "Unreachable" below means it can't fire through the usual path (parse the worklist, parse the solution, simulate), as used by `cli.mjs` and `batch.mjs`. Our simulator omits such checks or keeps them as defensive ones.
- **Numbers are read leniently.** Every numeric field, in both files, goes through JavaScript's `parseInt`, which reads the leading integer and ignores the rest: `12abc` reads as 12, `3.9` as 3 and `1e5` as 1. A field only counts as "not an integer" if it doesn't start with one.

### Solution file (`parseSolution`)

Checked in numerical order, line by line: `SB1` to `SB7`.

| Code | What it checks | Line | Ours | Notes |
|---|---|---|---|---|
| `SB1` | A line has fewer than 5 fields. | `testbench.mjs:47` | `ActionFormat` | Fields after the fifth are ignored. Ours requires exactly 5. |
| `SB2` | The timestep isn't a non-negative integer. | `testbench.mjs:58` | `ActionNotInteger` | Lenient `parseInt`; ours requires the whole field to be digits. |
| `SB3` | A timestep is smaller than the one on the line before. | `testbench.mjs:62` | `TimestepsOutOfOrder` | Equal timesteps are fine: several lines per timestep is normal. |
| `SB4` | The robot ID isn't a non-negative integer. | `testbench.mjs:66` | `ActionNotInteger` | **Code used twice** (next row). Lenient `parseInt`. |
| `SB4` | The robot ID is too big: equal to or greater than the worklist's robot count (with 5 robots, IDs run 0 to 4, so 5 and up fail). | `testbench.mjs:70` | `UnknownRobot` | Only checked if the caller passes the robot count. `cli.mjs` and `batch.mjs` do; the live page's call isn't in the vendored slices, so we don't know whether it does. |
| `SB5` | The same robot has two actions in one timestep. | `testbench.mjs:75` | `DuplicateRobotAction` | Checked before the action name and coordinates, so a duplicate line fails here even if it's malformed in other ways. |
| `SB6` | The action isn't `move`, `pick`, `fulfill`, `dock` or `undock`. | `testbench.mjs:79` | `UnknownActionKind` | Case-insensitive, like ours. |
| `SB7` | `x` or `y` isn't an integer. | `testbench.mjs:82` | `ActionNotInteger` | Lenient `parseInt` here too: `5abc` reads as 5 and `3.9` as 3; only a field like `abc` fails. Ours requires the whole field to be an integer. Negative or off-grid coordinates pass here; each action checks its own target later. |

### Worklist file (`parseWorklist`)

Blank and `#` lines are dropped first. `WL7`, `WL14` and `WL19` are each used twice (the count is missing / the count is invalid). Our worklist parser, `src/warehouse/parser.py`, is stricter and reports its own error types, which don't map one-to-one onto these.

**Checked in this order** (the order of the file's sections): `WL18`; robots `WL1`–`WL6`; SKUs `WL19`–`WL21`; pallets `WL7`–`WL11`, `WL22`, `WL13`, `WL12`; orders `WL14`, `WL15`, `WL17`, `WL16`, `WL24`.

| Code | What it checks | Line | Notes |
|---|---|---|---|
| `WL1` | The robot count isn't a non-negative integer. | `testbench.mjs:108` | |
| `WL2` | The file ends before all the robot lines. | `testbench.mjs:113` | |
| `WL3` | A robot line has fewer than 2 fields. | `testbench.mjs:118` | Extra fields are ignored. |
| `WL4` | A robot's `x` or `y` isn't an integer. | `testbench.mjs:123` | |
| `WL5` | A robot is off the 60×40 grid. | `testbench.mjs:126` | |
| `WL6` | A robot is in the same cell as an earlier robot. | `testbench.mjs:129` | |
| `WL7` | The file ends before the pallet count. | `testbench.mjs:152` | **Code used twice** (next row). |
| `WL7` | The pallet count isn't a non-negative integer. | `testbench.mjs:155` | |
| `WL8` | The file ends before all the pallet lines. | `testbench.mjs:159` | |
| `WL9` | A pallet line has fewer than 3 fields. | `testbench.mjs:163` | |
| `WL10` | A pallet's `x`, `y` or SKU isn't an integer. | `testbench.mjs:169` | |
| `WL11` | A pallet is off the grid. | `testbench.mjs:172` | Pallets *may* start on the zone rows (`y=0` or `y=39`). |
| `WL12` | A pallet is in the same cell as an earlier pallet. | `testbench.mjs:181` | Checked after `WL13`. |
| `WL13` | A pallet is in the same cell as a robot. | `testbench.mjs:180` | Checked before `WL12`, on the same line of input. |
| `WL14` | The file ends before the order count. | `testbench.mjs:187` | **Code used twice** (next row). |
| `WL14` | The order count isn't a non-negative integer. | `testbench.mjs:190` | |
| `WL15` | The file ends before all the order lines. | `testbench.mjs:194` | Content after the last order is ignored. |
| `WL16` | An order's SKU isn't a non-negative integer. | `testbench.mjs:201` | |
| `WL17` | An order line has no SKUs. | `testbench.mjs:196` | **Unreachable.** Blank lines were dropped first, so every order line has at least one token. Fuzzing 392 whitespace-only order lines through both engines never produced it. A consequence: a blank line meant as an empty order isn't one; the next line is read in its place. |
| `WL18` | Nothing is left after dropping blank and `#` lines. | `testbench.mjs:101` | Checked first. |
| `WL19` | The file ends before the SKU count. | `testbench.mjs:134` | **Code used twice** (next row). |
| `WL19` | The SKU count isn't a non-negative integer. | `testbench.mjs:137` | |
| `WL20` | The file ends before all the SKU capacity lines. | `testbench.mjs:142` | |
| `WL21` | A SKU's capacity isn't a positive integer. | `testbench.mjs:147` | Only the line's first field is read. |
| `WL22` | A pallet's SKU is negative or not declared. | `testbench.mjs:175` | Nothing checks that every ordered SKU has a pallet. |
| `WL23` | **Missing: no such code.** | none | The numbering jumps from `WL22` to `WL24`. |
| `WL24` | An order's SKU isn't declared. | `testbench.mjs:204` | |

### Initial state (`initialState`)

Checked in numerical order, for each robot and then each pallet.

| Code | What it checks | Line | Notes |
|---|---|---|---|
| `ST1` | Two robots start in the same cell. | `testbench.mjs:243` | **Unreachable** after `parseWorklist`, which already rejects this as `WL6`. |
| `ST2` | Two pallets start in the same cell. | `testbench.mjs:250` | **Unreachable**: `WL12` catches it first. |
| `ST3` | A pallet starts in a robot's cell. | `testbench.mjs:253` | **Unreachable**: `WL13` catches it first. |

### Each timestep (`stepTimestep`)

"Adjacent" always means one step up, down, left or right. The two-letter codes come after `Z`, as the alphabet wraps round.

**Checked in this order.** First every action on its own, in file order, against the state at the **start** of the timestep (`validateAction`): `A`, then by kind: move `B`, `C`, `E`; pick `I`, `K`, `AC`; fulfill `L`, `AB`, `M`; dock `N`, `P`, `Q`, `S`; undock `U`, `V`. Then conflicts between robots, across the whole timestep: moves `Y`, `Z` (`checkMoveConflicts`); docks `X` (`checkDockConflicts`); shared picks `AC` (`checkSharedPicks`); then each move's dragged pallets `F`, `G`, `H` (`checkDockedPalletMove`).

| Code | What it checks | Line | Ours (`Rule.`) | Notes |
|---|---|---|---|---|
| `A` | The robot doesn't exist. | `testbench.mjs:304` | `NO_SUCH_ROBOT` | **Unreachable** when `parseSolution` was given the robot count (see `SB4`). |
| `B` | A move's target isn't adjacent. | `testbench.mjs:307` | `MOVE_NOT_ADJACENT` | Also catches "move" to the robot's own cell. Checked before `C`, so a far-away off-grid target is a `B`. |
| `C` | A move's target is off the grid. | `testbench.mjs:308` | `MOVE_OUT_OF_BOUNDS` | |
| `D` | **Missing: no such code.** | none | | |
| `E` | A robot moves into a pallet that isn't docked to it. | `testbench.mjs:317` | `MOVE_INTO_PALLET` | Allowed if that pallet is being dragged away by a robot that moves this timestep. Moving into its own docked pallet's cell is fine. Robots in the target cell are checked later (`Z`). A pallet the referee has lost isn't seen, so moving onto it passes; ours rejects that as the strict rule `ENTER_LOST_PALLET`. |
| `F` | A dragged pallet would leave the grid. | `testbench.mjs:489` | `DRAGGED_PALLET_OUT_OF_BOUNDS` | Checked last, with `G` and `H`. |
| `G` | A dragged pallet would land on a robot that isn't moving. | `testbench.mjs:493` | `DRAGGED_PALLET_HITS_ROBOT` | Never compared with where *moving* robots land (gap 3 below); ours rejects that as the strict rule `SHARED_LANDING`. |
| `H` | A dragged pallet would land on a pallet that isn't docked to the same robot. | `testbench.mjs:505` | `DRAGGED_PALLET_HITS_PALLET` | Allowed if that pallet is itself being dragged away. Never compared with where other *dragged* pallets land (gap 2 below, which corrupts the referee's pallet lookup); ours rejects that as `SHARED_LANDING`. A lost pallet isn't seen either; ours rejects landing on one as `ENTER_LOST_PALLET`. |
| `I` | A pick's target isn't adjacent. | `testbench.mjs:324` | `PICK_NOT_ADJACENT` | |
| `J` | **Missing: no such code.** | none | | |
| `K` | No pallet at the pick target. | `testbench.mjs:326` | `PICK_NO_PALLET` | Any pallet works, including one docked to another robot. A pallet the referee has lost ("Validator gaps", the fifth problem) isn't found either; ours tracks those too. |
| `L` | A robot fulfills off the fulfillment row (`y=0`). | `testbench.mjs:334` | `FULFILL_OUTSIDE_ZONE` | A fulfill's coordinates are ignored. |
| `M` | No unfulfilled order matches the robot's storage exactly. | `testbench.mjs:339` | `FULFILL_NO_MATCHING_ORDER` | Two robots can both pass this for the last copy of an order; the second then silently does nothing. Ours rejects that as the strict rule `FULFILL_ORDER_TAKEN`. |
| `N` | A dock's target isn't adjacent. | `testbench.mjs:343` | `DOCK_NOT_ADJACENT` | |
| `O` | **Missing: no such code.** | none | | |
| `P` | No pallet at the dock target. | `testbench.mjs:345` | `DOCK_NO_PALLET` | A pallet the referee has lost ("Validator gaps", the fifth problem) isn't found; ours tracks those too. |
| `Q` | The pallet is already docked, to any robot (this one included). | `testbench.mjs:346` | `DOCK_ALREADY_DOCKED` | |
| `R` | **Missing: no such code.** | none | | |
| `S` | The robot already has 4 docked pallets. | `testbench.mjs:347` | none | **Can never fire.** Docked pallets keep their offset from the robot, so 4 of them fill every adjacent cell. Any dock target is then the robot's own pallet, which fails `Q` first. We left this rule out. |
| `T` | **Missing: no such code.** | none | | |
| `U` | No pallet at the undock target. | `testbench.mjs:354` | `UNDOCK_NO_PALLET` | No adjacency or bounds check, so some off-grid targets alias a real cell (gap 4 below). Ours rejects any off-grid undock as the strict rule `UNDOCK_OFF_GRID`. A pallet the referee has lost ("Validator gaps", the fifth problem) isn't found either; ours tracks those too. |
| `V` | The pallet isn't docked to this robot. | `testbench.mjs:355` | `UNDOCK_NOT_OWN_PALLET` | |
| `W` | **Missing: no such code.** | none | | |
| `X` | Two robots dock the same pallet. | `testbench.mjs:443` | `DOCK_SAME_PALLET` | Each passed `Q` alone, since both were checked against the start-of-timestep state. |
| `Y` | Two robots move into the same cell. | `testbench.mjs:423` | `MOVE_SAME_TARGET` | |
| `Z` | A robot moves into a cell where a robot that isn't moving stands. | `testbench.mjs:430` | `MOVE_INTO_STATIONARY_ROBOT` | Moving into a cell another robot is leaving passes, which allows trains, and also head-on swaps (gap 1 below). Ours rejects swaps as the strict rule `SWAP` unless swaps are allowed (`--allow-swaps`). <!-- TODO: a later PR turns off the no-swaps rule; when it lands, update this wording. --> |
| `AA` | **Missing: no such code.** | none | | |
| `AB` | A robot fulfills with empty storage. | `testbench.mjs:335` | `FULFILL_EMPTY_STORAGE` | |
| `AC` | One robot picks from an empty pallet. | `testbench.mjs:328` | `PICK_EMPTY_PALLET` | **Code used twice** (next row). |
| `AC` | Several robots together pick more from one pallet than it holds. | `testbench.mjs:463` | `PICKS_EXCEED_STOCK` | |

Our five strict rules (`SWAP`, `SHARED_LANDING`, `ENTER_LOST_PALLET`, `FULFILL_ORDER_TAKEN`, `UNDOCK_OFF_GRID`) have no referee code, because the referee accepts what they reject. They run after all the rules above.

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
