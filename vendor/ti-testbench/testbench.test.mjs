// Run: node --test vendor/ti-testbench/
//
// 1. Equivalence: the readable port (testbench.mjs) must behave exactly like the verbatim
//    original (original.mjs) on thousands of generated inputs, error messages included.
// 2. Documented behavior: rules the README doesn't spell out, and the validator gaps we
//    found, pinned as tests that run against BOTH engines.

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import * as original from "./original.mjs";
import * as readable from "./testbench.mjs";

const REPO = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const ENGINES = { original, readable };

// --- helpers -------------------------------------------------------------------------------

/** Deterministic PRNG (mulberry32) so failures reproduce. */
function rng(seed) {
  let a = seed >>> 0;
  const next = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  return {
    next,
    int: (lo, hi) => lo + Math.floor(next() * (hi - lo + 1)), // inclusive
    pick: (xs) => xs[Math.floor(next() * xs.length)],
  };
}

/** Run fn and capture either its value or its thrown message. */
function outcome(fn) {
  try {
    return { ok: fn() };
  } catch (error) {
    return { threw: String(error && error.message) };
  }
}

const mapEntries = (m) => [...m.entries()].sort((a, b) => a[0] - b[0]);

function normalizeWorklist(wl) {
  return { ...wl, orders: wl.orders.map(mapEntries) };
}

/** Everything observable about a state, as plain JSON. */
function normalizeState(s) {
  const occupancy = s.grid
    .map((row) => row.map((c) => (c.robot ? `R${c.robot.id}` : "") + (c.pallet ? `P${c.pallet.id}` : "")).join(","))
    .join("|");
  return {
    timestep: s.timestep,
    fulfilledOrders: s.fulfilledOrders,
    totalOrders: s.totalOrders,
    robots: s.robots.map((r) => ({ id: r.id, position: r.position, storage: mapEntries(r.storage), docked: r.dockedPallets })),
    pallets: s.pallets.map((p) => ({ id: p.id, position: p.position, sku: p.sku, docked: p.dockedToRobot, count: p.count, max: p.maxCount })),
    orders: s.orders.map((o) => o.fulfilled),
    occupancy,
  };
}

function normalizeResult(r) {
  return {
    error: r.error,
    completed: r.completed,
    score: r.score,
    final: normalizeState(r.finalState),
    states: r.states.map(normalizeState),
  };
}

function runBoth(worklistText, solutionText, options = {}) {
  const results = {};
  for (const [name, engine] of Object.entries(ENGINES)) {
    results[name] = outcome(() => {
      const wl = engine.parseWorklist(worklistText);
      const actions = engine.parseSolution(solutionText, wl.robots.length);
      return normalizeResult(engine.simulate(engine.initialState(wl), actions, options));
    });
  }
  return results;
}

// --- 1. equivalence -------------------------------------------------------------------------

test("original.mjs still holds the verbatim slices its header records", () => {
  const text = readFileSync(join(REPO, "vendor/ti-testbench/original.mjs"), "utf8");
  const sha = (body) => createHash("sha256").update(body, "utf8").digest("hex");
  const recorded = Object.fromEntries(
    [...text.matchAll(/^\/\/\s+(simulation|worklist)\s+\[\d+, \d+\)\s+sha256 ([0-9a-f]{64})$/gm)].map((m) => [m[1], m[2]]),
  );
  const simStart = text.indexOf("function tg(t,e){");
  const simEnd = text.indexOf("\n\nconst parseWorklistMinified = ");
  const wlStart = simEnd + "\n\nconst parseWorklistMinified = ".length;
  const wlEnd = text.indexOf(";\n\n\n// Exports");
  assert.equal(sha(text.slice(simStart, simEnd)), recorded.simulation, "simulation slice was edited");
  assert.equal(sha(text.slice(wlStart, wlEnd)), recorded.worklist, "worklist slice was edited");
});

test("both engines parse BIG_ORDER.txt and every invalid fixture identically", () => {
  const files = [join(REPO, "worklists/BIG_ORDER.txt")];
  for (const name of readdirSync(join(REPO, "worklists/invalid"))) {
    if (name.endsWith(".txt")) files.push(join(REPO, "worklists/invalid", name));
  }
  for (const file of files) {
    const text = readFileSync(file, "utf8");
    const [a, b] = Object.values(ENGINES).map((e) => outcome(() => normalizeWorklist(e.parseWorklist(text))));
    assert.deepEqual(b, a, file);
  }
});

const MINIMAL = "1\n5 5\n1\n10\n1\n10 10 0\n1\n0\n";
const JUNK = ["", " ", "x", "-1", "1.5", "7abc", "#", "# c", "999", "0", "3 4", "60 39", "\t2"];

test("worklist parsers agree on 3,000 fuzzed worklists", () => {
  const r = rng(1);
  for (let i = 0; i < 3000; i++) {
    const lines = MINIMAL.split("\n");
    for (let edits = r.int(1, 3); edits > 0; edits--) {
      const at = r.int(0, lines.length - 1);
      const op = r.int(0, 2);
      if (op === 0) lines.splice(at, 1);
      else if (op === 1) lines.splice(at, 0, r.pick(JUNK));
      else lines[at] = r.pick(JUNK);
    }
    const text = lines.join(r.pick(["\n", "\r\n"]));
    const [a, b] = Object.values(ENGINES).map((e) => outcome(() => normalizeWorklist(e.parseWorklist(text))));
    assert.deepEqual(b, a, JSON.stringify(text));
  }
});

test("solution parsers agree on 3,000 fuzzed solution files", () => {
  const r = rng(2);
  const fields = [() => String(r.int(-1, 4)), () => r.pick(["move", "PICK", "dock", "undock", "fulfill", "jump", ""]), () => r.pick(JUNK)];
  for (let i = 0; i < 3000; i++) {
    const lines = [];
    for (let n = r.int(0, 6); n > 0; n--) {
      if (r.next() < 0.1) {
        lines.push(r.pick(["", "# comment", "   "]));
        continue;
      }
      const parts = [String(r.int(-1, 3)), String(r.int(-1, 3)), fields[1](), String(r.int(-1, 5)), String(r.int(-1, 5))];
      if (r.next() < 0.2) parts[r.int(0, 4)] = fields[2]();
      if (r.next() < 0.1) parts.splice(r.int(0, 4), 1);
      lines.push(parts.join(r.pick([" ", "  ", "\t"])));
    }
    const text = lines.join("\n");
    const robotCount = r.pick([undefined, 2, 3]);
    const [a, b] = Object.values(ENGINES).map((e) => outcome(() => e.parseSolution(text, robotCount)));
    assert.deepEqual(b, a, JSON.stringify(text));
  }
});

/** A small warehouse packed into a corner near a zone row, so robots constantly interact. */
function randomScenario(r) {
  const nearTop = r.next() < 0.5;
  const ys = nearTop ? [0, 1, 2, 3, 4, 5] : [34, 35, 36, 37, 38, 39];
  const cells = [];
  for (const y of ys) for (let x = 0; x < 6; x++) cells.push({ x, y });
  for (let i = cells.length - 1; i > 0; i--) {
    const j = r.int(0, i);
    [cells[i], cells[j]] = [cells[j], cells[i]];
  }
  const nRobots = r.int(1, 4);
  const nSkus = r.int(1, 3);
  const nPallets = r.int(1, 8);
  const robots = cells.slice(0, nRobots);
  const pallets = cells.slice(nRobots, nRobots + nPallets).map((p) => ({ ...p, sku: r.int(0, nSkus - 1) }));
  const orders = [];
  for (let n = r.int(1, 3); n > 0; n--) {
    const order = [];
    for (let k = r.int(1, 3); k > 0; k--) order.push(r.int(0, nSkus - 1));
    orders.push(order.join(" "));
  }
  return [
    nRobots,
    ...robots.map((p) => `${p.x} ${p.y}`),
    nSkus,
    ...Array.from({ length: nSkus }, () => r.int(1, 3)),
    nPallets,
    ...pallets.map((p) => `${p.x} ${p.y} ${p.sku}`),
    orders.length,
    ...orders,
  ].join("\n");
}

const NEIGHBORS = [[1, 0], [-1, 0], [0, 1], [0, -1]];

/**
 * Propose one timestep of actions. Mostly plausible ones, read from the current state
 * (move to a neighbor cell, pick from or dock an adjacent pallet, undock an own pallet,
 * fulfill), so robots really do dock, drag pallets around and refill; sometimes junk,
 * so every error path stays exercised too.
 */
function randomTimestep(r, t, state) {
  const lines = [];
  const palletAt = new Map(state.pallets.map((p) => [`${p.position.x},${p.position.y}`, p]));
  for (const robot of state.robots) {
    if (r.next() < 0.2) continue;
    const { x, y } = robot.position;
    const adjacent = NEIGHBORS.map(([dx, dy]) => ({ x: x + dx, y: y + dy }));
    const adjacentPallets = adjacent.filter((c) => palletAt.has(`${c.x},${c.y}`));
    const ownPallets = state.pallets.filter((p) => p.docked === robot.id).map((p) => p.position);
    let type = r.pick(["move", "move", "move", "move", "pick", "pick", "dock", "undock", "fulfill"]);
    let target = r.pick(adjacent);
    if (type === "pick" && adjacentPallets.length) target = r.pick(adjacentPallets);
    if (type === "dock" && adjacentPallets.length) target = r.pick(adjacentPallets);
    if (type === "undock" && ownPallets.length) target = r.pick(ownPallets);
    if (r.next() < 0.1) {
      type = r.pick(["move", "pick", "dock", "undock", "fulfill"]);
      target = { x: r.int(-2, 61), y: r.int(-2, 41) };
    }
    lines.push(`${t} ${robot.id} ${type} ${target.x} ${target.y}`);
  }
  return lines;
}

test("engines agree on 400 random multi-robot scenarios, step by step", () => {
  const r = rng(3);
  let accepted = 0;
  let rejected = 0;
  let draggedPallets = 0;
  for (let scenario = 0; scenario < 400; scenario++) {
    const worklist = randomScenario(r);
    const solution = [];
    let state = runBoth(worklist, "", { validateOnly: true }).original.ok.final;
    for (let t = 0; t < 40; t++) {
      let committed = false;
      for (let attempt = 0; attempt < 30 && !committed; attempt++) {
        const proposal = [...solution, ...randomTimestep(r, t, state)];
        const text = proposal.join("\n");
        // Full per-timestep snapshots are slow to build; compare them on 10% of runs.
        const results = runBoth(worklist, text, { validateOnly: r.next() < 0.9 });
        assert.deepEqual(results.readable, results.original, `scenario ${scenario}\n${worklist}\n---\n${text}`);
        if (results.original.ok && results.original.ok.error === null) {
          solution.splice(0, solution.length, ...proposal);
          const moved = results.original.ok.final.pallets.some(
            (p, i) => p.docked !== null && (p.position.x !== state.pallets[i].position.x || p.position.y !== state.pallets[i].position.y),
          );
          if (moved) draggedPallets++;
          state = results.original.ok.final;
          committed = true;
          accepted++;
        } else {
          rejected++;
        }
      }
      if (!committed) break;
    }
  }
  // Both branches must be exercised heavily, or the comparison proves little.
  assert.ok(accepted > 2000, `only ${accepted} accepted timesteps`);
  assert.ok(rejected > 2000, `only ${rejected} rejected timesteps`);
  // And the interesting dynamics must actually happen: robots dragging docked pallets.
  assert.ok(draggedPallets > 200, `only ${draggedPallets} timesteps moved a docked pallet`);
});

// --- 2. documented behavior (each runs against both engines) --------------------------------

/** Robots and pallets on row 10; enough SKU stock that nothing runs out. */
function check(worklistText, solutionText) {
  const results = runBoth(worklistText, solutionText, { validateOnly: true });
  assert.deepEqual(results.readable, results.original);
  return results.original.ok;
}

const WL_TWO_ROBOTS = "2\n10 20\n11 20\n1\n100\n1\n30 30 0\n1\n0\n";

test("trains: a robot may move into a cell being vacated in the same timestep", () => {
  const result = check(WL_TWO_ROBOTS, "0 1 move 12 20\n0 0 move 11 20");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.robots.map((r) => r.position), [{ x: 11, y: 20 }, { x: 12, y: 20 }]);
});

test("GAP: head-on swaps are accepted (robots pass through each other)", () => {
  const result = check(WL_TWO_ROBOTS, "0 0 move 11 20\n0 1 move 10 20");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.robots.map((r) => r.position), [{ x: 11, y: 20 }, { x: 10, y: 20 }]);
});

test("GAP: two docked pallets may land in the same empty cell", () => {
  // Robot 0 at (10,10) docks the pallet at (11,10); robot 1 at (13,11) docks the pallet at (13,10).
  // Then robot 0 moves right and robot 1 moves left: both pallets land on (12,10).
  const wl = "2\n10 10\n13 11\n1\n100\n2\n11 10 0\n13 10 0\n1\n0\n";
  const result = check(wl, "0 0 dock 11 10\n0 1 dock 13 10\n1 0 move 11 10\n1 1 move 12 11");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.pallets.map((p) => p.position), [{ x: 12, y: 10 }, { x: 12, y: 10 }]);
});

test("GAP: a robot and another robot's docked pallet may land in the same cell", () => {
  // Robot 0 pushes its docked pallet from (11,10) to (12,10) while robot 1 moves up into (12,10).
  const wl = "2\n10 10\n12 11\n1\n100\n1\n11 10 0\n1\n0\n";
  const result = check(wl, "0 0 dock 11 10\n1 0 move 11 10\n1 1 move 12 10");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.robots[1].position, { x: 12, y: 10 });
  assert.deepEqual(result.final.pallets[0].position, { x: 12, y: 10 });
});

// Is a shared landing (gaps 2 and 3) harmless? The referee does check entering a cell, but only
// against what stands there at the start of the timestep (E, G, H, Z), and compares destinations
// only between two robots (Y). These tests pin what an overlap leads to afterwards.

test("GAP consequence: two pallets in one cell corrupt the referee's pallet lookup", () => {
  // Pallets of SKU 0 and SKU 1 land together on (12,10), as in the gap-2 test above. The referee
  // finds pallets by cell in a map with one entry per cell, so the later one hides the earlier one.
  const wl = "3\n10 10\n13 11\n12 9\n2\n100\n100\n2\n11 10 0\n13 10 1\n1\n0\n";
  const land = "0 0 dock 11 10\n0 1 dock 13 10\n1 0 move 11 10\n1 1 move 12 11\n";
  // A pick at the shared cell reaches only the SKU 1 pallet.
  const picked = check(wl, land + "2 2 pick 12 10");
  assert.equal(picked.error, null);
  assert.deepEqual(picked.final.robots[2].storage, [[1, 1]]);
  // Robot 0 can't undock its own pallet: the lookup returns robot 1's.
  assert.match(check(wl, land + "2 0 undock 12 10").error, /error V/);
  // Once robot 1 drags its pallet away, the SKU 0 pallet is gone from the lookup altogether:
  // it can't be picked or undocked, and a robot can walk onto it.
  const leave = land + "2 1 move 12 12\n";
  assert.match(check(wl, leave + "3 2 pick 12 10").error, /error K/);
  assert.match(check(wl, leave + "3 0 undock 12 10").error, /error U/);
  const walked = check(wl, leave + "3 2 move 12 10");
  assert.equal(walked.error, null);
  assert.deepEqual(walked.final.robots[2].position, { x: 12, y: 10 });
  assert.deepEqual(walked.final.pallets[0].position, { x: 12, y: 10 });
});

test("GAP consequence: a pallet landing under a robot can be left there", () => {
  // Robots and pallets are looked up separately, so nothing is corrupted, but the overlap can
  // outlast the timestep: robot 0 undocks the pallet right under robot 1.
  const wl = "2\n10 10\n12 11\n1\n100\n1\n11 10 0\n1\n0\n";
  const result = check(wl, "0 0 dock 11 10\n1 0 move 11 10\n1 1 move 12 10\n2 0 undock 12 10");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.robots[1].position, { x: 12, y: 10 });
  assert.deepEqual(result.final.pallets[0].position, { x: 12, y: 10 });
  assert.equal(result.final.pallets[0].docked, null);
});

test("GAP: undock accepts an off-grid target that shares a lookup key with a docked pallet", () => {
  // Cells are looked up by 100*y + x, and undock targets aren't bounds-checked:
  // (111, 19) gives 100*19 + 111 = 2011, the key of the docked pallet's cell (11, 20).
  const wl = "1\n10 20\n1\n100\n1\n11 20 0\n1\n0\n";
  const result = check(wl, "0 0 dock 11 20\n1 0 undock 111 19");
  assert.equal(result.error, null);
  assert.equal(result.final.pallets[0].docked, null);
});

test("moving into a stationary robot is rejected (error Z)", () => {
  const result = check(WL_TWO_ROBOTS, "0 0 move 11 20");
  assert.match(result.error, /error Z/);
});

test("robot storage is unlimited, and fulfill ignores its coordinates", () => {
  const wl = "1\n5 1\n1\n300\n1\n5 2 0\n1\n" + Array(150).fill("0").join(" ") + "\n";
  const picks = Array.from({ length: 150 }, (_, t) => `${t} 0 pick 5 2`);
  const result = check(wl, [...picks, "150 0 move 5 0", "151 0 fulfill 99 99"].join("\n"));
  assert.equal(result.completed, true);
  assert.equal(result.score, 152);
});

test("a pallet docked and parked on the replenishment row refills in the same timestep", () => {
  // Robot at (5,38) picks the only unit, docks the pallet, moves down to y=39 (refill), picks again.
  const wl = "1\n5 38\n1\n1\n1\n6 38 0\n1\n0 0\n";
  const result = check(wl, "0 0 pick 6 38\n1 0 dock 6 38\n2 0 move 5 39\n3 0 pick 6 39");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.robots[0].storage, [[0, 2]]);
});

test("comments and blank lines are allowed in solution files; actions after completion are never checked", () => {
  const wl = "1\n5 1\n1\n5\n1\n5 2 0\n1\n0\n";
  const result = check(wl, "# pick then deliver\n\n0 0 pick 5 2\n1 0 move 5 0\n2 0 fulfill 0 0\n9 0 move 0 0");
  assert.equal(result.completed, true);
  assert.equal(result.score, 3);
});

test("a pick from a pallet that another robot drags away uses the pallet's start-of-timestep cell", () => {
  // Robot 0 at (10,10) docked the pallet at (11,10); robot 1 at (11,11) picks it while robot 0
  // drags it right. Validation and the pick both use the start-of-timestep state: picks apply
  // before moves, so robot 1 gets the item and the pallet ends up at (12,10).
  const wl = "2\n10 10\n11 11\n1\n100\n1\n11 10 0\n1\n0\n";
  const result = check(wl, "0 0 dock 11 10\n1 0 move 11 10\n1 1 pick 11 10");
  assert.equal(result.error, null);
  assert.deepEqual(result.final.robots[1].storage, [[0, 1]]);
  assert.deepEqual(result.final.pallets[0], { id: 0, position: { x: 12, y: 10 }, sku: 0, docked: 0, count: 99, max: 100 });
});

test("every pallet a robot drags is checked, even after one lands in a cell being vacated", () => {
  // Robot 0 at (10,10) drags pallets 0 (east of it) and 1 (south of it) one step east.
  // Pallet 0 lands on (12,10), which robot 1 is vacating by dragging pallet 2 away: fine.
  // Pallet 1 lands on (11,11), where undocked pallet 3 sits: error H, even though the
  // earlier pallet's check passed.
  const wl = "2\n10 10\n13 10\n1\n100\n4\n11 10 0\n10 11 0\n12 10 0\n11 11 0\n1\n0\n";
  const result = check(wl, "0 0 dock 11 10\n0 1 dock 12 10\n1 0 dock 10 11\n2 0 move 11 10\n2 1 move 14 10");
  assert.equal(result.error, "timestep 2: error H: robot 0's docked pallet 1 would collide with undocked pallet 3 at (11, 11)");
});
