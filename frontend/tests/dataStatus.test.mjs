import { test } from "node:test";
import assert from "node:assert/strict";
import { entryLabels, entryState } from "../src/lib/dataStatus.ts";

const base = {risk_p0_veto: false, risk_data_anomaly: false, cycle_code: "LAUNCH", cycle_label: "启动",
  total_pos_cap: 50, single_pos_cap: 15};

test("missing data and zero caps never read as an entry clearance", () => {
  assert.equal(entryState({...base, cycle_code:"UNKNOWN", total_pos_cap:0}), "data_missing");
  assert.equal(entryState({...base, risk_p0_veto:true, risk_data_anomaly:true}), "data_missing");
  assert.equal(entryState({...base, single_pos_cap:0}), "cap_zero");
  assert.match(entryLabels.data_missing, /暂停开仓/);
});

test("verified P0 and market closed are separate from unavailable data", () => {
  assert.equal(entryState({...base, risk_p0_veto:true, cycle_code:"UNKNOWN"}), "p0_veto");
  assert.equal(entryState({...base, cycle_label:"非交易时段", risk_p0_veto:true}), "closed");
  assert.equal(entryState(base), "open");
  assert.equal(entryState(base, "data_missing"), "data_missing");
});
