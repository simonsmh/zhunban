import type { Fund, FundProfile } from "./investing";

// Both the ETF board and the workspace finder must match the index even when
// a fund's exchange abbreviation uses a different form (纳指 vs 纳斯达克).
const aliases = new Map([
  ["纳斯达克100", "纳指ETF 纳指100ETF 纳斯达克ETF 纳斯达克100ETF NASDAQ100 NASDAQ-100 NDX"],
]);

export function fundTokens(query: string) {
  return query.normalize("NFKC").toLowerCase().trim().split(/\s+/).filter(Boolean)
    .map(word => word.replace(/^(sh|sz)(\d{6})$/, "$2.$1"));
}

export function matchesFund(row: Fund, profile: FundProfile | undefined, words: string[], group = "") {
  if (group === "research" ? !row.research : group && group !== row.group) return false;
  if (!words.length) return true;
  const text = [row.thscode, row.name, row.group, profile?.name, profile?.target, aliases.get(row.group)]
    .join(" ").normalize("NFKC").toLowerCase();
  return words.every(word => text.includes(word));
}

// Existing S&P snapshots predate the explicit cross-border flag.
export function isCrossBorder(row: Fund) {
  return row.cross_border ?? !!row.supplement;
}
