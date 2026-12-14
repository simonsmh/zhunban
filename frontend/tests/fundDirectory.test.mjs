import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { fundTokens, isCrossBorder, matchesFund, resolveFundGroup } from "../src/lib/fundDirectory.ts";

const { items } = JSON.parse(readFileSync(new URL("../../backend/app/data/etf_profiles.json", import.meta.url), "utf8"));
const nasdaq = ["159941.SZ", "513100.SH", "513300.SH"];
const sp500 = ["159612.SZ", "159655.SZ", "513500.SH", "513650.SH"];
function find(query, group = "") {
  const words = fundTokens(query);
  return Object.keys(items).filter(thscode => {
    const profile = items[thscode];
    return matchesFund({ thscode, name: profile.name, group: profile.group }, profile, words, group);
  }).sort();
}

test("Nasdaq aliases find all three exchange abbreviations locally and in the finder", () => {
  for (const query of ["纳指", "纳指ETF", "纳指100", "纳斯达克", "纳斯达克100", "nasdaq", "NASDAQ-100", "NDX"]) {
    assert.deepEqual(find(query), nasdaq, query);
  }
  assert.deepEqual(find("纳指 华夏"), ["513300.SH"]);
  assert.deepEqual(find("ＮＡＳＤＡＱ １００ 国泰"), ["513100.SH"]);
  assert.deepEqual(find("SZ159941"), ["159941.SZ"]);
  assert.deepEqual(find("513100.sh"), ["513100.SH"]);
});

test("S&P has its own label while old links and frozen boards still resolve", () => {
  for (const query of ["标普500", "标普 500", "标普ETF", "S&P 500", "SP500", "跨境宽基"]) {
    assert.deepEqual(find(query), sp500, query);
  }
  const groups = [{ name: "标普500" }, { name: "纳斯达克100" }];
  assert.deepEqual(find("", resolveFundGroup("跨境宽基", groups)), sp500);
  assert.equal(resolveFundGroup("纳斯达克100", groups), "纳斯达克100");
  assert.equal(resolveFundGroup("标普500", [{ name: "跨境宽基" }]), "跨境宽基");
  assert.ok(matchesFund({ group: "跨境宽基" }, undefined, fundTokens("SP500")));
});

test("Nasdaq, S&P and research filters remain independent", () => {
  assert.deepEqual(find("", "纳斯达克100"), nasdaq);
  assert.deepEqual(find("", "标普500"), sp500);
  assert.deepEqual(find("纳指", "标普500"), []);
  assert.deepEqual(find("标普", "纳斯达克100"), []);
  assert.deepEqual(find("NASDAQ", "research"), []);
  assert.ok(matchesFund({ research: true }, undefined, [], "research"));
  assert.ok(isCrossBorder({ supplement: true })); // older S&P snapshot
  assert.ok(isCrossBorder({ cross_border: true, supplement: false }));
  assert.ok(!isCrossBorder({ research: true }));
});
