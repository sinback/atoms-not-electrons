// Offline tests for verify_original.mjs: no network. The live check runs daily in the
// upstream-drift workflow instead, so a change on the testbench's side never blocks a merge.

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { checkBundle, readProvenance } from "./verify_original.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const sha256 = (text) => createHash("sha256").update(text, "utf8").digest("hex");

test("reads the provenance recorded in original.mjs's header", () => {
  const p = readProvenance(readFileSync(join(HERE, "original.mjs"), "utf8"));
  assert.match(p.deployment, /^dpl_\w+$/);
  assert.equal(p.bundlePath, "/_next/static/chunks/59c0c5a573f2ee65.js");
  assert.match(p.bundleSha256, /^[0-9a-f]{64}$/);
  assert.deepEqual(
    p.slices.map((s) => s.name),
    ["simulation", "worklist"],
  );
  for (const s of p.slices) assert.ok(s.start < s.end);
});

/** A fake bundle whose provenance we compute ourselves, standing in for the real one. */
function fakeBundle() {
  const text = "AAAA" + "function rules(){return 1}" + "BBBB" + "function parse(){return 2}" + "CCCC";
  const slices = [
    { name: "simulation", start: 4, end: 30 },
    { name: "worklist", start: 34, end: 60 },
  ].map((s) => ({ ...s, sha256: sha256(text.slice(s.start, s.end)) }));
  return { text, provenance: { deployment: "dpl_x", bundlePath: "/b.js", bundleSha256: sha256(text), slices } };
}

test("an identical bundle reports no change", () => {
  const { text, provenance } = fakeBundle();
  const result = checkBundle(text, provenance);
  assert.equal(result.changed, false);
  assert.equal(result.lines.filter((l) => l.startsWith("- ✅")).length, 3);
});

test("a change outside the slices is reported, but the slices still read as unchanged", () => {
  const { text, provenance } = fakeBundle();
  const result = checkBundle(text.replace("BBBB", "BBBX"), provenance);
  assert.equal(result.changed, true);
  assert.match(result.lines[0], /^- ❌ Bundle sha256/);
  assert.ok(result.lines.slice(1).every((l) => l.startsWith("- ✅")));
});

test("a change inside a slice names that slice", () => {
  const { text, provenance } = fakeBundle();
  const result = checkBundle(text.replace("return 2", "return 3"), provenance);
  assert.equal(result.changed, true);
  assert.ok(result.lines.some((l) => l.startsWith("- ❌ The `worklist` slice")));
  assert.ok(result.lines.some((l) => l.startsWith("- ✅ The `simulation` slice")));
});
