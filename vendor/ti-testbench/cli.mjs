#!/usr/bin/env node
// Score a solution locally with the official testbench's rules. No network access.
//
//   node vendor/ti-testbench/cli.mjs SOLUTION [WORKLIST] [--engine original|readable]
//
// WORKLIST defaults to worklists/BIG_ORDER.txt. The engine defaults to `original`, the
// verbatim testbench code (the real referee); `readable` is our equivalent port.
// Prints one JSON object. Exit code: 0 if the solution completes every order,
// 1 if it is invalid or incomplete, 2 for usage errors.

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import * as original from "./original.mjs";
import * as readable from "./testbench.mjs";

const ENGINES = { original, readable };
const REPO = join(dirname(fileURLToPath(import.meta.url)), "..", "..");

function main(argv) {
  const args = [...argv];
  let engineName = "original";
  const flag = args.indexOf("--engine");
  if (flag !== -1) {
    engineName = args[flag + 1];
    args.splice(flag, 2);
  }
  const engine = ENGINES[engineName];
  if (!engine || args.length < 1 || args.length > 2) {
    console.error("usage: node vendor/ti-testbench/cli.mjs SOLUTION [WORKLIST] [--engine original|readable]");
    return 2;
  }
  const [solutionPath, worklistPath = join(REPO, "worklists/BIG_ORDER.txt")] = args;

  let report;
  try {
    const worklist = engine.parseWorklist(readFileSync(worklistPath, "utf8"));
    const actions = engine.parseSolution(readFileSync(solutionPath, "utf8"), worklist.robots.length);
    const result = engine.simulate(engine.initialState(worklist), actions, { validateOnly: true });
    report = {
      engine: engineName,
      completed: result.completed,
      score: result.score,
      error: result.error,
      fulfilledOrders: result.finalState.fulfilledOrders,
      totalOrders: result.finalState.totalOrders,
      actions: actions.length,
    };
  } catch (error) {
    // Parse errors (SB*, WL*, ST*) are thrown rather than returned.
    report = { engine: engineName, completed: false, score: -1, error: String(error.message) };
  }
  console.log(JSON.stringify(report, null, 2));
  return report.completed ? 0 : 1;
}

process.exitCode = main(process.argv.slice(2));
