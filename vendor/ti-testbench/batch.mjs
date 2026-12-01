#!/usr/bin/env node
// Batch runner for differential tests: one JSON request per stdin line, one JSON reply per
// stdout line, using the verbatim referee (original.mjs). Lets a Python test keep a single
// Node process alive for thousands of comparisons. No network access.
//
// Request:  {"worklist": "<worklist text>", "solution": "<solution text>"}
// Reply:    {"ok": {error, completed, score, final}}  or  {"threw": "<message>"}
//   final = {robots: [{x, y, storage: [[sku, n], ...], docked: [palletId, ...]}],
//            pallets: [{x, y, docked, count}], fulfilled: [bool, ...]}

import { createInterface } from "node:readline";

import * as referee from "./original.mjs";

function run({ worklist, solution }) {
  try {
    const wl = referee.parseWorklist(worklist);
    const actions = referee.parseSolution(solution, wl.robots.length);
    const r = referee.simulate(referee.initialState(wl), actions, { validateOnly: true });
    const s = r.finalState;
    return {
      ok: {
        error: r.error,
        completed: r.completed,
        score: r.score,
        final: {
          robots: s.robots.map((robot) => ({
            x: robot.position.x,
            y: robot.position.y,
            storage: [...robot.storage.entries()].sort((a, b) => a[0] - b[0]),
            docked: robot.dockedPallets,
          })),
          pallets: s.pallets.map((p) => ({ x: p.position.x, y: p.position.y, docked: p.dockedToRobot, count: p.count })),
          fulfilled: s.orders.map((o) => o.fulfilled),
        },
      },
    };
  } catch (error) {
    return { threw: String(error && error.message) };
  }
}

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
for await (const line of lines) {
  if (line.trim()) process.stdout.write(JSON.stringify(run(JSON.parse(line))) + "\n");
}
