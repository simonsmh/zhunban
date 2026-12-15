import assert from "node:assert/strict";
import { test } from "node:test";
import { auctionLabel } from "../src/lib/auction.ts";

const item = (state, pct = null, status = "PENDING") => ({
  auction_status: status, auction_pct: pct, auction_quote_state: state,
});

test("the target day and loading states are not fetch errors", () => {
  assert.equal(auctionLabel(item("before"), false), "等待目标日 09:25");
  assert.equal(auctionLabel(item("loading"), true), "正在获取…");
  assert.equal(auctionLabel(item("not_ready"), true), "等待竞价结果发布");
  assert.equal(auctionLabel(item(undefined), true), "待竞价核对");
});

test("missing prints are not the same as a failed source", () => {
  assert.equal(auctionLabel(item("missing"), true), "暂无当日竞价成交数据");
  assert.match(auctionLabel(item("failed"), true), /行情源暂不可用/);
});

test("observing a real zero or a limit opening is not approval", () => {
  assert.equal(auctionLabel(item("ready", 0), true), "待手动核对");
  assert.equal(auctionLabel(item("needs_book", 10), true), "缺竞价盘口，暂停信号");
  assert.equal(auctionLabel(item("checked", 0, "VALID"), true), "");
});
