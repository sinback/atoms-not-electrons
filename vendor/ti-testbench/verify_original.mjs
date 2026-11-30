#!/usr/bin/env node
// Check that the official testbench still serves the code vendored in original.mjs.
//
//   node vendor/ti-testbench/verify_original.mjs                # fetch the live page and bundle
//   node vendor/ti-testbench/verify_original.mjs --bundle FILE  # check a bundle you downloaded
//
// Everything it compares against comes from original.mjs's provenance header: the
// deployment ID, the bundle path, the bundle's SHA-256, and each slice's offsets and
// SHA-256. Prints a Markdown report (the upstream-drift workflow uses it as an issue body).
//
// Exit codes: 0 = unchanged; 1 = something changed upstream; 2 = couldn't check (network, usage).
// Live mode makes two GET requests (the page and one script file) and nothing else.

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const SITE = "https://www.atomsnotelectrons.com";
const PAGE = `${SITE}/submit`;
const HERE = dirname(fileURLToPath(import.meta.url));

const sha256 = (text) => createHash("sha256").update(text, "utf8").digest("hex");

/** The values recorded in original.mjs's header comment. */
export function readProvenance(originalText) {
  const field = (re, what) => {
    const m = originalText.match(re);
    if (!m) throw Error(`original.mjs header has no ${what}`);
    return m;
  };
  const slices = [...originalText.matchAll(/^\/\/\s+(\w+)\s+\[(\d+), (\d+)\)\s+sha256 ([0-9a-f]{64})$/gm)].map((m) => ({
    name: m[1],
    start: Number(m[2]),
    end: Number(m[3]),
    sha256: m[4],
  }));
  if (slices.length === 0) throw Error("original.mjs header lists no slices");
  return {
    deployment: field(/^\/\/ Deployment:\s+(dpl_\w+)$/m, "deployment")[1],
    bundlePath: field(/^\/\/ Bundle:\s+(\S+)$/m, "bundle path")[1],
    bundleSha256: field(/^\/\/ Bundle:\s+\S+\n\/\/\s+sha256 ([0-9a-f]{64})$/m, "bundle sha256")[1],
    slices,
  };
}

/** Compare a bundle's text with the provenance. Returns report lines and whether anything differs. */
export function checkBundle(bundleText, provenance) {
  const lines = [];
  let changed = false;
  const bundleSha = sha256(bundleText);
  if (bundleSha === provenance.bundleSha256) {
    lines.push(`- ✅ Bundle \`${provenance.bundlePath}\` is byte-for-byte the one we vendored (sha256 \`${bundleSha.slice(0, 12)}…\`).`);
  } else {
    changed = true;
    lines.push(`- ❌ Bundle sha256 is \`${bundleSha.slice(0, 12)}…\`, not the recorded \`${provenance.bundleSha256.slice(0, 12)}…\`.`);
  }
  for (const slice of provenance.slices) {
    const piece = bundleText.slice(slice.start, slice.end);
    if (sha256(piece) === slice.sha256) {
      lines.push(`- ✅ The \`${slice.name}\` slice [${slice.start}, ${slice.end}) is unchanged.`);
    } else {
      changed = true;
      lines.push(
        `- ❌ The \`${slice.name}\` slice [${slice.start}, ${slice.end}) differs. The rules code may have changed or moved; re-vendor and re-run the equivalence tests.`,
      );
    }
  }
  return { lines, changed };
}

async function fetchText(url) {
  const response = await fetch(url, { headers: { "User-Agent": "atoms-not-electrons upstream-drift check (daily)" } });
  if (!response.ok) throw Error(`GET ${url} returned HTTP ${response.status}`);
  return response.text();
}

async function main(argv) {
  const provenance = readProvenance(readFileSync(join(HERE, "original.mjs"), "utf8"));
  const lines = ["## Upstream testbench check", ""];
  let changed = false;

  const flag = argv.indexOf("--bundle");
  if (flag !== -1) {
    if (!argv[flag + 1]) {
      console.error("usage: node vendor/ti-testbench/verify_original.mjs [--bundle FILE]");
      return 2;
    }
    lines.push(`Checked a local bundle: \`${argv[flag + 1]}\``, "");
    const result = checkBundle(readFileSync(argv[flag + 1], "utf8"), provenance);
    lines.push(...result.lines);
    changed = result.changed;
  } else {
    let page;
    try {
      page = await fetchText(PAGE);
    } catch (error) {
      console.log(`Couldn't check: ${error.message}`);
      return 2;
    }
    lines.push(`Checked ${PAGE} on ${new Date().toISOString()}.`, "");
    const deployments = [...new Set(page.match(/dpl_\w+/g) || [])];
    if (deployments.length === 1 && deployments[0] === provenance.deployment) {
      lines.push(`- ✅ The page is still deployment \`${provenance.deployment}\`.`);
    } else {
      changed = true;
      lines.push(
        `- ❌ The page is now deployment ${deployments.map((d) => `\`${d}\``).join(", ") || "(none found)"}, not \`${provenance.deployment}\`. Tutor Intelligence redeployed the site.`,
      );
    }
    if (page.includes(provenance.bundlePath)) {
      let bundle;
      try {
        bundle = await fetchText(`${SITE}${provenance.bundlePath}`);
      } catch (error) {
        console.log(`Couldn't check: ${error.message}`);
        return 2;
      }
      const result = checkBundle(bundle, provenance);
      lines.push(...result.lines);
      changed ||= result.changed;
    } else {
      changed = true;
      lines.push(
        `- ❌ The page no longer loads \`${provenance.bundlePath}\`. The rules code now lives in a different script file; find it (search the page's scripts for the action names, e.g. \`undock\`), re-vendor, and re-run the equivalence tests.`,
      );
    }
  }

  lines.push(
    "",
    changed
      ? "**Something changed upstream.** Our vendored copy in `vendor/ti-testbench/` may no longer match the referee. See `vendor/ti-testbench/README.md`."
      : "**No change:** our vendored copy still matches the live testbench.",
  );
  console.log(lines.join("\n"));
  return changed ? 1 : 0;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  process.exitCode = await main(process.argv.slice(2));
}
