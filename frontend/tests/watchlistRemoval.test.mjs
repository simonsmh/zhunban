import assert from "node:assert/strict";
import { test } from "node:test";
import { api } from "../src/lib/api.ts";

test("two clicks submit one DELETE; other rows can still be removed", async t => {
  const replies = new Map();
  const send = t.mock.method(globalThis, "fetch", (url, opts) => {
    assert.equal(opts.method, "DELETE");
    assert.equal(opts.credentials, "include");
    return new Promise(resolve => replies.set(url, id => resolve(Response.json({ deleted: id }))));
  });
  const first = api.deleteWatchlist(17);
  const repeat = api.deleteWatchlist(17);
  const other = api.deleteWatchlist(26);
  assert.equal(send.mock.callCount(), 2);
  assert.equal(first, repeat);
  replies.get("/api/watchlist/26")(26);
  await other;
  replies.get("/api/watchlist/17")(17);
  await Promise.all([first, repeat]);
});

test("a stale or forbidden row is not acknowledged, and a later click starts a fresh request", async t => {
  const send = t.mock.method(globalThis, "fetch", async () => Response.json(
    { detail: "预案标的不存在" }, { status: 404 }));
  await assert.rejects(api.deleteWatchlist(17), { status: 404, detail: "预案标的不存在" });
  send.mock.mockImplementation(async () => Response.json({ detail: "请求来源未授权" }, { status: 403 }));
  await assert.rejects(api.deleteWatchlist(17), { status: 403, detail: "请求来源未授权" });
  send.mock.mockImplementation(async () => Response.json({ deleted: 17 }));
  await api.deleteWatchlist(17);
  assert.equal(send.mock.callCount(), 3);
});

test("an empty, mismatched or lost receipt is never treated as confirmation or retried", async t => {
  const send = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  await assert.rejects(api.deleteWatchlist(4), SyntaxError);
  send.mock.mockImplementation(async () => Response.json({ deleted: 5 }));
  await assert.rejects(api.deleteWatchlist(4), /回执/);
  send.mock.mockImplementation(async () => { throw new DOMException("Timed out", "TimeoutError"); });
  await assert.rejects(api.deleteWatchlist(4), { name: "TimeoutError" });
  assert.equal(send.mock.callCount(), 3);
});
