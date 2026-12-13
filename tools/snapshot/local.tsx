import { useCallback, useMemo, useState, type ComponentProps } from "react";
import { readFundChart, chartBatchURL, type ChartBatch } from "@/lib/fundCharts";
import type { Etfs, Research } from "@/lib/investing";
import type { LabResponse } from "@/lib/lab";
import type { MarketOverview, KlineResponse } from "@/lib/types";

type Measurement = { net_pnl: number; return_pct: number; triggered: number; valued_at_end: number };
type Pair = { baseline: Measurement; experiment: Measurement };
type Comparison = Pair & {
  experiment: Measurement & { fixed_exit: { stop_loss_pct: number; take_profit_pct: number } };
  comparison: { sessions: number; samples: number; start_date: string; end_date: string };
  shares: number;
  by_close: Array<Pair & { sealed: boolean; samples: number }>;
  observation_minutes: number;
};
type Snapshot = {
  routes: Record<string, unknown> & {
    "/api/research": Research;
    "/api/backtests/overnight"?: {report: {through: string}};
    "/api/market/overview": MarketOverview;
    "/api/etfs": Etfs;
  };
  files: Record<string, [string, string]>;
  short?: Comparison;
  asof: string;
};
export const data: Snapshot = (window as Window & { ARCHIVE?: Snapshot }).ARCHIVE!;
export const API_BASE = "";
const views = new Map<string, unknown>();

export function useView<T>(key: string, initial: T) {
  const [value, set] = useState(() => (views.get(key) as T | undefined) ?? initial);
  const update = useCallback((next: T) => { views.set(key, next); set(next); }, [key]);
  return [value, update] as const;
}

function read(key: string) {
  if (!key) return;
  if (key === "/api/research?view=screen") return data.routes["/api/research"];
  if (key === "/api/research/lab") {
    // Older captures already contain the dated NAV in their ETF board. A
    // frozen copy can never wait for another background publication.
    const lab = data.routes[key] as LabResponse | undefined;
    const basis = data.routes["/api/etfs"].disclosures?.["513500.SH"]?.basis;
    return lab && { ...lab, observation_checking: false, valuation: lab.valuation ?? { "513500.SH": basis } };
  }
  if (Object.hasOwn(data.routes, key)) return data.routes[key];
  if (key.startsWith("/api/etfs/")) {
    const code = key.split("?")[0].split("/")[3];
    const fund = data.routes["/api/etfs"].items.find(s => s.thscode === code);
    if (fund) return readFundChart(data.routes[chartBatchURL] as ChartBatch, fund);
  }
  if (key.startsWith("/api/news?event_id=")) return {items: [], sources: {}};
}
export const refresh = async () => {};
export function useResource(key: string) {
  const item = useMemo(() => read(key), [key]);
  return { data: item, error: key && !item ? "此项目未包含在这次归档中" : null, busy: false, refresh };
}
export function useMarket() {
  return { overview: data.routes["/api/market/overview"], apiError: null, refreshOverview: refresh };
}
export function useSession() { return useResource("/api/session"); }
export const api = {
  getMarketKline: async (code: string, period: string, isIndex: boolean, limit: number) => {
    const k = read(`/api/market/kline?code=${code}&period=${period}&is_index=${isIndex}&limit=${limit}`);
    if (!k) throw Error("未收录此行情");
    return k as KlineResponse;
  },
  syncLiveNews: refresh,
};
export async function request() { throw Error("离线文件只读，请在在线工作台操作"); }
export function current() {
  const where = location.hash.slice(1);
  return where.startsWith("/") && !where.startsWith("//") ? where : "/";
}
export function useSearchParams() { return new URL(current(), "https://offline.invalid").searchParams; }

type LinkProps = ComponentProps<"a"> & { href: string; prefetch?: boolean };
export default function Link({ href, prefetch: _prefetch, ...props }: LinkProps) {
  return <a {...props} href={"#" + href} />;
}
