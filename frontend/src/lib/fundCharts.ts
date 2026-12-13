import type { Etfs, Fund, FundChart, Point } from "./investing";

export const chartBatchURL = "/api/etfs/charts/batch";

/** Use the same cache entry when opening a chart from the dashboard or the ETF list. */
export function fundChartKey(selected: Fund, board: Etfs) {
  const asOf = selected.last_date || (board.slot === "15:00" ? board.date : board.previous_date);
  return "/api/etfs/" + selected.thscode + "?as_of=" + (asOf || "")
    + "&minutes=" + (board.turnover_as_of || "") + "-" + (board.turnover_count || 0);
}

export type ChartBatch = {
  version: string;
  data: {
    days: string[];
    times: string[];
    sessions: [string, string] | null;
    series: Record<string, {
      source: string | null;
      milli: (number | null)[];
      cents?: { prior: number[]; latest: number[]; source: string };
    }>;
  };
};

function expand(deltas: number[], size: number): number[] {
  if (deltas.length !== size) throw new Error("分时长度不一致");
  let sum = 0;
  return deltas.map(d => {
    if (!Number.isSafeInteger(d) || d < 0 || !Number.isSafeInteger(sum += d)) throw new Error("分时金额异常");
    return sum / 100;
  });
}

export function readFundChart(batch: ChartBatch, fund: Fund): FundChart | undefined {
  const { days, times, series, sessions } = batch.data;
  const entry = series[fund.thscode];
  if (!entry || days.length !== entry.milli.length) return;
  const points: Point[] = [];
  let price = 0;
  for (const [index, change] of entry.milli.entries()) {
    if (change === null) continue;
    price += change;
    if (!Number.isSafeInteger(change) || !Number.isSafeInteger(price) || price <= 0) return;
    points.push([days[index], price / 1000]);
  }
  if (fund.last_date && points.at(-1)?.[0] !== fund.last_date) return;
  const chart: FundChart = { thscode: fund.thscode, name: fund.name, source: entry.source, points };
  if (entry.cents && sessions) {
    try {
      chart.turnover = { previous: sessions[0], day: sessions[1], source: entry.cents.source, times,
        prior: expand(entry.cents.prior, times.length), latest: expand(entry.cents.latest, times.length) };
    } catch { return; } // Back off to the single-symbol endpoint if the packed amounts are inconsistent.
  }
  return chart;
}
