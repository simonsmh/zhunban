import type { Fund, FundProfile } from "./investing";

// Both the ETF board and the workspace finder must match the index even when
// a fund's exchange abbreviation uses a different form (纳指 vs 纳斯达克).
const aliases = new Map([
  ["标普500", "跨境宽基 标普ETF S&P500 S&P 500 SP500 SPX"],
  ["纳斯达克100", "纳指ETF 纳指100ETF 纳斯达克ETF 纳斯达克100ETF NASDAQ100 NASDAQ-100 NDX"],
]);

// Old links and saved filters called this S&P-only group 跨境宽基. Frozen
// snapshots may still serve that name even when opened through a new link.
export function resolveFundGroup(group: string, groups?: readonly { name: string }[]) {
  if (group !== "跨境宽基" && group !== "标普500") return group;
  return groups?.some(g => g.name === "跨境宽基") && !groups.some(g => g.name === "标普500")
    ? "跨境宽基" : "标普500";
}

export function fundTokens(query: string) {
  return query.normalize("NFKC").toLowerCase().trim().split(/\s+/).filter(Boolean)
    .map(word => word.replace(/^(sh|sz)(\d{6})$/, "$2.$1"));
}

export function matchesFund(row: Fund, profile: FundProfile | undefined, words: string[], group = "") {
  if (group === "research" ? !row.research : group && group !== row.group) return false;
  if (!words.length) return true;
  const text = [row.thscode, row.name, row.group, profile?.name, profile?.target, aliases.get(resolveFundGroup(row.group))]
    .join(" ").normalize("NFKC").toLowerCase();
  return words.every(word => text.includes(word));
}

// Existing S&P snapshots predate the explicit cross-border flag.
export function isCrossBorder(row: Fund) {
  return row.cross_border ?? !!row.supplement;
}
