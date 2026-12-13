// Compare the actual browser engine with the independent Decimal reconstruction.
// All input comes from app.audit_custom's checked, historical market archives.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { gunzipSync } from "node:zlib";
import { fileURLToPath } from "node:url";

const dir = process.argv[2];
if (!dir) throw Error("Specify the directory created by python -m app.audit_custom");
const read = filename => readFileSync(join(dir, filename));
const digest = blob => createHash("sha256").update(blob).digest("hex");
const summary = JSON.parse(read("summary.json"));
const study = JSON.parse(read("study.json"));
assert.equal(summary.schema, "zhunban.custom.audit.v1");
assert.equal(summary.through, study.through);
assert.equal(summary.protocol, digest(readFileSync(new URL("../docs/custom-protocol.md", import.meta.url))));
assert.equal(summary.hashes.forecasts, digest(read("forecasts.json")));
const risk = JSON.parse(read("forecasts.json"));
const temp = mkdtempSync(join(tmpdir(), "zhunban-audit-"));
const require = createRequire(import.meta.url);
const result = { monthlyRows:0, truncatedPredictions:0, accounts:0, sessions:0, trades:0, decisions:0,
  maxDailyDifference:0, maxTradeDifference:0 };

function compare(actual, expected, path, table) {
  if (actual === expected) return;
  if (typeof actual === "number" && typeof expected === "number") {
    const delta = Math.abs(actual - expected);
    if (table === "daily") result.maxDailyDifference = Math.max(result.maxDailyDifference, delta);
    if (table === "trades") result.maxTradeDifference = Math.max(result.maxTradeDifference, delta);
    // The independent report publishes depths to four decimal places in percentage points.
    if (delta <= (path.endsWith("/depth_pct") ? 0.000050000001 : 1e-7)) return;
  }
  if (expected && actual && typeof expected === "object" && typeof actual === "object") {
    if (Array.isArray(expected)) {
      assert.equal(actual.length, expected.length, path);
      for (let i=0; i<expected.length; i++) compare(actual[i], expected[i], path+"/"+i, table);
    } else {
      for (const k of Object.keys(expected)) compare(actual[k], expected[k], path+"/"+k, table);
    }
    return;
  }
  assert.equal(actual, expected, path);
}

try {
  execFileSync(process.execPath, ["node_modules/typescript/bin/tsc", "src/lib/lab.ts", "--target", "es2022",
    "--lib", "dom,esnext", "--skipLibCheck", "--strict", "--module", "commonjs", "--outDir", temp],
    { cwd:fileURLToPath(new URL("../frontend/", import.meta.url)), stdio:"inherit" });
  const { localRisk } = require(join(temp, "localRisk.js"));
  const { validateLab, replayLab, weights } = require(join(temp, "lab.js"));
  const months = validateLab(study);
  for (const [id, expected] of Object.entries({ ...study.risk.models, ...risk.models })) {
    const ratios = expected.weights ?? weights[id];
    const rows = localRisk(study, ratios);
    assert.deepEqual(rows, expected.records, "forecast rows "+id);
    result.monthlyRows += rows.length;
    for (const [i,row] of rows.entries()) {
      if (row.forecast_pct === null) continue;
      const closes = study.closes.slice(0, study.entries[i].index+1);
      const cut = localRisk({ ...study, closes }, ratios);
      assert.equal(cut.length, i+1);
      assert.deepEqual(cut[i], { ...row, realized_pct:null }, id+" "+row.date);
      result.truncatedPredictions++;
    }
  }
  for (const item of [...summary.runs, ...summary.boundaries]) {
    assert.match(item.id, /^[BC][0-9]+$/);
    assert.equal(item.file, "papers/"+item.id+".json.gz");
    const blob = read(item.file);
    assert.equal(digest(blob), item.sha256, item.id);
    const expected = JSON.parse(gunzipSync(blob));
    assert.deepEqual(item.params, expected.params);
    const actual = replayLab(study, item.params, months);
    for (const table of ["daily","trades","participation","decisions","stats","pnl","effects"]) {
      compare(actual[table], expected[table], item.id+"/"+table, table);
    }
    result.accounts++;
    result.sessions += actual.stats.sessions;
    result.decisions += actual.decisions.length;
    result.trades += actual.trades.length;
  }
  assert.equal(result.accounts, 1164);
  assert.equal(result.truncatedPredictions, 1170);
  console.log(JSON.stringify(result, null, 2));
} finally {
  rmSync(temp, { recursive:true, force:true });
}
