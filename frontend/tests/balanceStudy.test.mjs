import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { balancePath, balanceThrough, balanceTopics, plans, scenarios, selection, summarize } from "../src/lib/balanceStudy.ts";

const file = readFileSync(new URL("../src/data/balance-20261214.json", import.meta.url));
const snapshot = JSON.parse(file);
const { capital, dates } = snapshot;

// Reference results from the unrounded cash ledgers, not from the displayed chart.
const checks = {
  A: [[40, 0, 0, 0, 30, 30], 6.937054, -19.547491, 10.344225, 456151.44],
  B: [[20, 20, 0, 0, 30, 30], 8.221206, -16.234043, 8.265848, 528249.25],
  C: [[20, 10, 10, 0, 30, 30], 8.727884, -15.642254, 8.464246, 559469.57],
  D: [[20, 10, 5, 5, 30, 30], 7.900639, -17.079134, 8.426468, 509331.97],
  E: [[20, 15, 5, 0, 30, 30], 8.479417, -15.853493, 8.336659, 543953.84],
  F: [[20, 15, 0, 5, 30, 30], 7.665670, -17.319344, 8.336026, 495863.46],
  G: [[20, 10, 10, 0, 20, 40], 8.062562, -10.995289, 7.585295, 518808.12],
};

test("the dated publication contains only shared parameters, weights and daily portfolio NAV", () => {
  assert.equal(createHash("sha256").update(file).digest("hex"),
    "f2a07915b34d65c66f571879bbe0058b6df76dfae9bc04f15edcd6129e291a19");
  const { dates: calendar, plans: series, ...parameters } = snapshot;
  assert.deepEqual(parameters, {
    capital: 200000, commissionBp: 2.5, minimum: 5, slippageBp: 2.5, lot: 100,
    symbols: ["510300.SH", "513500.SH", "513100.SH", "159920.SZ", "518880.SH", "511010.SH"],
  });
  assert.equal(calendar.length, 2986);
  assert.deepEqual(calendar.slice(0, 2), ["2014-08-29", "2014-09-01"]);
  assert.equal(calendar.at(-1), "2026-12-14");
  assert.ok(calendar.every((d, i) => Number.isFinite(Date.parse(d)) && (!i || d > calendar[i - 1])));
  assert.deepEqual(Object.keys(series), plans);
  assert.deepEqual(plans, Object.keys(checks));
});

for (const id of plans) {
  test(id + ": reproduce the independently audited full-period results from the same dates", () => {
    const row = snapshot.plans[id];
    const [weights, annual, dd, volatility, ending] = checks[id];
    assert.deepEqual(Object.keys(row).sort(), ["nav", "weights"]);
    assert.deepEqual(row.weights, weights);
    assert.equal(row.nav.length, dates.length);
    assert.equal(row.nav[0], 1);
    assert.ok(row.nav.every(x => Number.isFinite(x) && x > 0));
    const out = summarize(dates, row.nav, capital);
    assert.ok(Math.abs(out.annual - annual) < 1e-6);
    assert.ok(Math.abs(out.worst - dd) < 1e-6);
    assert.ok(Math.abs(out.volatility - volatility) < 1e-6);
    assert.ok(Math.abs(out.ending - ending) < .005);
    assert.equal(dates[out.peak], "2026-01-29");
    assert.equal(dates[out.trough], "2026-11-25");
    assert.equal(out.dd.length, dates.length);
    assert.equal(out.dd[out.peak], 0);
    assert.equal(Math.min(...out.dd), out.worst);
  });
}

test("the two Hang Seng comparisons have different funding legs and matched references", () => {
  const choose = text => selection(new URLSearchParams(text));
  assert.deepEqual(choose(""), { plan: "B", vs: "A", view: "nav" });
  assert.deepEqual(choose("plan=D"), { plan: "D", vs: "C", view: "nav" });
  assert.deepEqual(choose("plan=F"), { plan: "F", vs: "B", view: "nav" });
  assert.deepEqual(choose("plan=G&vs=C&view=dd"), { plan: "G", vs: "C", view: "dd" });
  assert.deepEqual(choose("plan=B&vs=C&view=dd"), { plan: "B", vs: "C", view: "dd" });
  assert.deepEqual(choose("plan=__proto__&vs=unknown&view=xyz"), choose(""));
  for (const id of plans) {
    assert.notEqual(choose("plan=" + id + "&vs=" + id).vs, id);
    assert.ok(plans.includes(scenarios[id].against));
  }
});

test("research shortcuts keep the standalone route, funding leg and intended chart", () => {
  assert.equal(balancePath, "/lab/balance");
  assert.equal(balanceThrough, dates.at(-1));
  assert.deepEqual(balanceTopics.map(({ href, name }) => {
    const url = new URL(href, "https://example.test");
    assert.equal(url.pathname, balancePath);
    const state = selection(url.searchParams);
    assert.equal(name, scenarios[state.plan].name);
    return state;
  }), [
    { plan: "C", vs: "B", view: "nav" },
    { plan: "F", vs: "B", view: "nav" },
    { plan: "G", vs: "C", view: "dd" },
  ]);
});

test("drawdowns use only running peaks; shortening a path cannot change its past", () => {
  const nav = [1, 1.2, .9, 1.5, .75, 1.3];
  const full = summarize(dates.slice(0, 6), nav, capital);
  assert.deepEqual(full.dd.slice(0, 5), [0, 0, -25, 0, -50]);
  assert.equal(full.peak, 3);
  assert.equal(full.trough, 4);
  for (const id of ["C", "G"]) {
    const n = dates.indexOf("2025-12-31") + 1;
    const path = snapshot.plans[id].nav;
    const prefix = summarize(dates.slice(0, n), path.slice(0, n), capital);
    assert.deepEqual(summarize(dates, path, capital).dd.slice(0, n), prefix.dd);
    assert.equal(prefix.worst.toFixed(2), id === "C" ? "-10.80" : "-10.65");
  }
});
