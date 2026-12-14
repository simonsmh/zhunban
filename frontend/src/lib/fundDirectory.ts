import type { Etfs, Fund, FundProfile } from "./investing";

// These are separate return series. The old “黄金” link is now a combined
// list filter only; it never creates a pooled quote or a mixed peer table.
export const goldBenchmarks = new Map([
  ["黄金9999", "上金所 Au99.99 现货实盘合约收盘价"],
  ["上海金", "上金所上海金（SHAU）午盘定盘价"],
]);

// Older snapshots of the two gold benchmarks predate the family field.
function fundFamily(row: Fund) {
  return row.family ?? (goldBenchmarks.has(row.group) ? "黄金" : undefined);
}

export function fundFamilies(board: Pick<Etfs, "items" | "groups">) {
  const families = new Set<string>();
  for (const row of board.items) {
    const family = fundFamily(row);
    if (family) families.add(family);
  }
  // Legacy snapshots can already offer the family name as a regular group.
  for (const group of board.groups) families.delete(group.name);
  return [...families];
}

// Both the ETF board and the workspace finder must match the index even when
// a fund's exchange abbreviation uses a different form (纳指 vs 纳斯达克).
const aliases = new Map([
  ["恒生指数", "恒指 恒生ETF 恒指ETF 恒生指数ETF"],
  ["恒生科技", "恒科 恒科ETF 恒生科技ETF 恒生科技指数ETF"],
  ["恒生中国企业", "恒生国企 恒生国企ETF 恒生中国企业ETF 国企指数 H股ETF"],
  ["恒生互联网科技业", "恒生互联网ETF 恒生互联ETF"],
  ["恒生生物科技", "恒生香港上市生物科技 HSHKBIO"],
  ["1-3年国债", "短期国债 短久期国债"],
  ["5年国债", "五年国债"],
  ["10年国债", "十年国债"],
  ["中债30年国债", "三十年国债 超长期国债"],
  ["上证30年国债", "三十年国债 超长期国债"],
  ["黄金9999", "黄金ETF 黄金现货 金ETF Au99.99 Au9999 GOLD"],
  ["上海金", "黄金ETF 黄金现货 上海金ETF SHAU GOLD"],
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
    .map(word => word.replace(/(\d)[至–—~](?=\d)/g, "$1-").replace(/^(sh|sz)(\d{6})$/, "$2.$1"));
}

export function matchesFund(row: Fund, profile: FundProfile | undefined, words: string[], group = "") {
  const family = fundFamily(row);
  if (group === "research") {
    if (!row.research) return false;
  } else if (group && group !== row.group && group !== family) return false;
  if (!words.length) return true;
  const text = [row.thscode, row.name, row.group, family, row.profile_name, profile?.name, profile?.target,
    family === "港股" ? "港股ETF 香港ETF HK Hong Kong" : "", aliases.get(resolveFundGroup(row.group))]
    .join(" ").normalize("NFKC").toLowerCase();
  return words.every(word => {
    // The short labels also occur inside 港股通恒生ETF and 港股通恒生科技ETF.
    // Keep the unqualified index query exact; full trading names still work.
    if (family === "港股") {
      if (word === "恒指" || word === "恒生etf") return row.group === "恒生指数";
      if (word === "恒生科技" || word === "恒生科技etf") return row.group === "恒生科技";
    }
    // “10年国债” is not the “5-10年国债” range, even though it is a substring.
    if (family === "国债") {
      const term = word.match(/^\d+(?:-\d+)?年/)?.[0];
      if (term && term !== row.group.match(/\d+(?:-\d+)?年/)?.[0]) return false;
    }
    // Match an index code exactly: HSI must not pick up HSISC or HSIII.
    return word === row.benchmark_code?.toLowerCase() || text.includes(word);
  });
}

// Existing S&P snapshots predate the explicit cross-border flag.
export function isCrossBorder(row: Fund) {
  return row.cross_border ?? !!row.supplement;
}
