## Milestones for completing this project

0. ✅ Add rules to protect PROJECT_INSTRUCTIONS.md and worklists/BIG_ORDER.txt from modification (so that agents can't accidentally mess them up). git doesn't track file writeability permissions, so we'll need a GitHub Action to ensure that if these files are modified, PRs can't be merged. If we can disable the Write MCP call on the files or get agents to run `chmod -w` on them in their sandbox, that would be good too.
   - Done in five layers (see README, "Guardrails"). The `protected-files` and `tests` checks are now required by the `main` ruleset.
1. ✅ Write a parser for order worklists, and tests for that parser.
   - Two-phase parser with located, typed errors in `src/warehouse/`. Tests cover the real input against the spec, every invalid fixture, every error path, and property-based round trips and single-fault mutations.
2. ✅ Vendor the official testbench's rules engine as a reference validator.
   - The testbench at atomsnotelectrons.com/submit validates solutions entirely in the browser. Its rules live in a few pure JavaScript functions, which are the most precise statement of the rules we have.
   - Vendor the exact original code (with provenance), plus a hand-written readable port proven equivalent to it by differential tests.
   - Add a CLI that scores a solution file locally, with no server contact. Run it in CI.
   - Document the rules the README doesn't spell out, and confirm with tests the validator gaps we suspect (simultaneous moves into one cell, head-on swaps). We'll report them to Tutor Intelligence with our submission, and plan that our initial solution submission to Tutor won't exploit what we suspect to be bugs.
3. ✅ Write our own simulator in Python, differential-tested against the reference validator.
   - `src/warehouse/sim/`: live state laid out as ECS (entity-component-system, a data-layout pattern from game development; see docs/design/advertisements.md): entity IDs, component arrays, and one system per referee phase. Plus `python -m warehouse simulate`.
   - Same semantics as the reference, but stricter where the README is: no two entities in one cell, even when moving simultaneously, and no head-on swaps. Trains (a robot moving into a cell being vacated in the same direction) are allowed.
   - Fast enough to sit inside a solver's search loop.
   - Consider an ECS-style live state (entities, plain-data components, per-tick systems in the referee's action order). See [`docs/design/advertisements.md`](docs/design/advertisements.md).
4. ~~ASCII visualizer: frame snapshots that agents and humans can both read, then a step-through viewer.~~ **Dropped.**
   - The official testbench already steps through any solution file, and it handled our 172,541-timestep one. A viewer of our own would duplicate it.
   - We also don't want a rendering we wrote ourselves to be treated as evidence that a solution works. Evidence comes from the referee. To diagnose a rejected timestep, the simulator already reports the rule, the timestep and the robot, and its state can be queried directly.
5. ✅ Naive baseline: one robot. Validate it locally, and submit it early as a safety net.
   - Done ahead of milestones 3 and 4, to have something valid to submit. Two styles in [`naive/`](naive/README.md), both accepted by the vendored referee: a milk run (299,257 timesteps) and a "supermarket" shelf at the top row (172,541). The supermarket was submitted on 2026-12-01 and is on the leaderboard at 172,541.
   - "No docking" turned out to be impossible: 44 SKUs have more demand than starting stock, so even the naive robot drags pallets to the bottom row.
6. Optimize: multiple robots in parallel, docking high-runner pallets near the fulfillment row, batching replenishment, and anything else the score rewards.
   - Starting direction: pallets advertise through per-SKU distance fields, robots carrying high-runner pallets act as mobile shelves, and tasks bid for robots in a per-tick market. See [`docs/design/advertisements.md`](docs/design/advertisements.md).
