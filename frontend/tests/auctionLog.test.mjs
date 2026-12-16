import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { test } from "node:test";
import { counters, diagnosis, parseLog, readLog, week } from "../src/lib/auctionLog.ts";

const today = "2026-12-16";
const counts = Object.fromEntries(Object.keys(counters).map(k => [k, 0]));
const base = { source: "scheduled", timezone: "Asia/Shanghai", today, slots_per_window: 15, days: [] };
const row = { date: today, observed_slots: 15 };
const log = (...days) => ({ ...base, days });

test("calendar labels use the Shanghai date, not browser time or a local DST transition", () => {
  assert.deepEqual(week("2027-01-03"), [
    "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03",
  ]);
  assert.equal(week("2024-03-02")[4], "2024-02-29");
  assert.deepEqual(parseLog(base, false), { today, days: [] });
});

test("public data never projects extra fields even if sent by a proxy", () => {
  assert.deepEqual(parseLog(log({ ...row, ...counts, raw: "not-a-log" }), false),
    { today, days: [{ date: today, observed: 15 }] });
  assert.equal(parseLog(log({ ...row, observed_slots: 0 }), false), null);
  assert.equal(parseLog(log({ ...row, observed_slots: 0, ...counts }), true).days[0].observed, 0);
});

test("bad sources, impossible coverage, stale days and duplicate results never display as success", () => {
  for (const body of [null, { ...base, today: "2026-02-30" }, { ...base, source: "page" },
    { ...base, slots_per_window: 16 }, log(row, row), log({ ...row, observed_slots: 16 }),
    log({ ...row, observed_slots: "12" }), log({ ...row, date: "2026-12-09" }),
    log({ ...row, date: "2026-12-17" })]) assert.equal(parseLog(body, false), null);
  for (const b of [row, { ...counts, ...row, failed: -1 }, { ...row, ...counts, fresh_quotes: 1 },
    { ...row, ...counts, fresh_ready: 1 }, { ...row, ...counts, attempted: 1 }])
    assert.equal(parseLog(log(b), true), null);
});

test("reused books, no-scope, still-running batches and errors are distinct from new quotes", () => {
  assert.match(diagnosis({ ...counts, reused_book: 1, ready: 1 }), /未确认/);
  assert.match(diagnosis({ ...counts, no_scope: 1 }), /待核对目标/);
  assert.match(diagnosis({ ...counts, batches: 1 }), /尚无结果/);
  assert.match(diagnosis({ ...counts, scan_error: 1 }), /异常/);
  const c = { ...counts, finished: 1, attempted: 3, fresh_quotes: 2, new_quotes: 3, reused_book: 1, ready: 2, fresh_ready: 1 };
  const d = parseLog(log({ ...row, ...c, raw: "ignore" }), true);
  assert.deepEqual(d.days[0].counts, c);
  assert.match(diagnosis(d.days[0].counts), /新取到 2 条.*1 条当批证据完整/);
});

test("two same-origin GETs with no credentials, redirects, retry or raw errors; header only on explicit unlock", async t => {
  const token = randomBytes(32).toString("base64url");
  const signal = new AbortController().signal;
  globalThis.window = { isSecureContext: true };
  t.after(() => { delete globalThis.window; });
  const seen = [];
  const mock = t.mock.method(globalThis, "fetch", async (url, init) => {
    seen.push([url, init]);
    return url === "/api/health/auction" ? Response.json(base) :
      Response.json({ detail: "private-text" }, { status: 403 });
  });
  assert.deepEqual(await readLog(signal), { today, days: [] });
  assert.equal(await readLog(signal, ""), "invalid");
  window.isSecureContext = false;
  assert.equal(await readLog(signal, token), "insecure");
  window.isSecureContext = true;
  assert.equal(await readLog(signal, token), "locked");
  assert.equal(mock.mock.callCount(), 2);
  assert.deepEqual(seen.map(([url]) => url), ["/api/health/auction", "/api/ops/auction"]);
  for (const [, init] of seen) {
    assert.equal(init.cache, "no-store");
    assert.equal(init.credentials, "omit");
    assert.equal(init.mode, "same-origin");
    assert.equal(init.redirect, "error");
    assert.equal(init.referrerPolicy, "no-referrer");
    assert.equal(init.signal, signal);
    assert.equal(init.body, undefined);
  }
  assert.deepEqual(seen[0][1].headers, {});
  assert.ok(seen[1][1].headers.Authorization === "Bearer " + token);
  mock.mock.mockImplementation(async () => { throw new Error("private-text"); });
  assert.equal(await readLog(signal, token), "unavailable");
  assert.equal(mock.mock.callCount(), 3);
});
