import type { MarketRisk, ShortEntryStatus } from "./types";

export const entryLabels: Record<ShortEntryStatus, string> = {
  closed: "休市 · 暂停信号",
  p0_veto: "P0 已锁定",
  data_missing: "数据不足 · 暂停开仓",
  cap_zero: "仓位上限为 0 · 暂停开仓",
  open: "P0 放行",
};

export function entryState(risk: MarketRisk, provided?: ShortEntryStatus): ShortEntryStatus {
  if (provided) return provided;
  // An older API or offline snapshot can omit the server's explicit state.
  if (risk.cycle_label === "非交易时段") return "closed";
  if (risk.risk_p0_veto && !risk.risk_data_anomaly) return "p0_veto";
  if (risk.risk_data_anomaly || risk.cycle_code === "UNKNOWN") return "data_missing";
  return Math.min(risk.total_pos_cap, risk.single_pos_cap) <= 0 ? "cap_zero" : "open";
}
