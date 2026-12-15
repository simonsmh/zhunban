import type {
  AlertHistoryItem,
  BacktestTimeline,
  ExitBacktestInput,
  ExitBacktestResult,
  ExitTrackingParameters,
  ExitTrackingProfile,
  KlineResponse,
  LiveQuoteLookup,
  MarketOverview,
  NewsEventItem,
  OpenPosition,
  PushSubItem,
  StockTimeline,
  TimelinePhase,
  TimelineScheme,
  TradeAnalytics,
  TradeLogItem,
  WatchlistCandidateBatch,
  WatchlistCandidatesResponse,
  WatchlistResponse,
} from "./types";

// HTTP, including CSV downloads, always uses the same-origin Next rewrite.
export const API_BASE = "";
const MARKET_OVERVIEW_PATH = "/api/market/overview";
const BACKTEST_TIMELINE_PATH = "/api/backtests/exit/timeline";
export const marketOverviewUrl = `${API_BASE}${MARKET_OVERVIEW_PATH}`;

export function getWsUrl(): string {
  if (process.env.NEXT_PUBLIC_WS_URL) {
    return process.env.NEXT_PUBLIC_WS_URL;
  }
  if (typeof window !== "undefined") {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = new URL(process.env.NEXT_PUBLIC_API_BASE_URL || window.location.origin, window.location.origin);
    return `${url.protocol === "https:" ? "wss:" : proto}//${url.host}/ws`;
  }
  return "ws://localhost:8000/ws";
}

export async function request<T>(path: string, init?: RequestInit, prior?: { value?: T; tag?: string }): Promise<T> {
  const headers = new Headers(init?.headers);
  if (prior?.tag && prior.value !== undefined) headers.set("If-None-Match", prior.tag);
  if (typeof init?.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`${API_BASE}${path}`, {
    cache: "no-store",
    credentials: "include",
    signal: AbortSignal.timeout(path.includes("backtests/") ? 120000 : 20000),
    ...init,
    headers,
  });

  if (res.status === 304 && prior?.tag && prior.value !== undefined) return prior.value;
  if (!res.ok) {
    const body = await res.text();
    let errBody: unknown;
    try { errBody = JSON.parse(body); } catch { errBody = body; }
    const detail = (errBody as { detail?: unknown })?.detail;
    const err = new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`) as Error & { status: number; detail: unknown };
    err.status = res.status;
    err.detail = (errBody as { detail?: unknown })?.detail ?? errBody;
    throw err;
  }
  if (prior) prior.tag = res.headers.get("ETag") ?? undefined;
  return (await res.json()) as T;
}

const chartResponses = new Map<string, { expiresAt: number; response: Promise<KlineResponse> }>();

function getMarketKline(code: string, period: "day" | "intraday", isIndex = false, limit = 80, scenario = "") {
  const path = `/api/market/kline?code=${encodeURIComponent(code)}&period=${period}&is_index=${isIndex}&limit=${limit}`;
  const key = `${scenario}:${path}`;
  const cached = chartResponses.get(key);
  if (cached && cached.expiresAt > Date.now()) return cached.response;

  const response = request<KlineResponse>(path);
  const entry = { expiresAt: Infinity, response };
  chartResponses.set(key, entry);
  if (chartResponses.size > 64) {
    const oldest = chartResponses.keys().next().value;
    if (oldest !== undefined) chartResponses.delete(oldest);
  }
  void response.then(
    (data) => {
      if (data.status === "OK" && !(scenario === "live_feed" && data.source === "server_snapshot")) {
        entry.expiresAt = Date.now() + (period === "day" ? 30000 : 5000);
      } else if (chartResponses.get(key) === entry) {
        chartResponses.delete(key);
      }
    },
    () => {
      if (chartResponses.get(key) === entry) chartResponses.delete(key);
    },
  );
  return response;
}

// Coalesce repeat clicks, but never retry a write after a lost response.
const removingPlans = new Map<number, Promise<void>>();
function deleteWatchlist(id: number) {
  const pending = removingPlans.get(id);
  if (pending) return pending;
  const task = request<{ deleted: number }>(`/api/watchlist/${id}`, { method: "DELETE" })
    .then(reply => {
      if (reply?.deleted !== id) throw new Error("移出回执与预案不匹配");
    })
    .finally(() => removingPlans.delete(id));
  removingPlans.set(id, task);
  return task;
}

export const api = {
  getExitTracking: () => request<ExitTrackingProfile>("/api/portfolio/exit-tracking"),
  saveExitTracking: (parameters: ExitTrackingParameters) =>
    request<ExitTrackingParameters>("/api/portfolio/exit-tracking", { method: "PUT", body: JSON.stringify(parameters) }),
  runExitBacktest: (input: ExitBacktestInput) =>
    request<ExitBacktestResult>("/api/backtests/exit", { method: "POST", body: JSON.stringify(input) }),
  getBacktestTimeline: (timelineId: string, phase: TimelinePhase, scheme: TimelineScheme, signal: AbortSignal) =>
    request<BacktestTimeline>(`${BACKTEST_TIMELINE_PATH}?${new URLSearchParams({ timeline_id: timelineId, phase, scheme })}`, { signal }),
  getBacktestStockTimeline: (timelineId: string, phase: TimelinePhase, scheme: TimelineScheme, sampleId: number, signal: AbortSignal) =>
    request<StockTimeline>(`${BACKTEST_TIMELINE_PATH}?${new URLSearchParams({
      timeline_id: timelineId, phase, scheme, sample_id: String(sampleId),
    })}`, { signal }),
  getMarketOverview: () => request<MarketOverview>(MARKET_OVERVIEW_PATH, { cache: "default" }),
  getMarketKline,
  lookupQuote: (code: string) =>
    request<LiveQuoteLookup>(`/api/quotes/lookup?code=${encodeURIComponent(code)}`),
  searchQuotes: (query: string) =>
    request<{ items: Array<{ stock_code: string; stock_name: string }> }>(
      `/api/quotes/search?q=${encodeURIComponent(query)}`,
    ),

  getWatchlist: () => request<WatchlistResponse>("/api/watchlist"),
  getWatchlistCandidates: () => request<WatchlistCandidatesResponse>("/api/watchlist/candidates"),
  startWatchlistCandidateBatch: (stockCodes: string[]) =>
    request<WatchlistCandidateBatch>("/api/watchlist/candidate-batches", {
      method: "POST",
      body: JSON.stringify({ stock_codes: stockCodes }),
    }),
  getWatchlistCandidateBatch: (id: string) =>
    request<WatchlistCandidateBatch>(`/api/watchlist/candidate-batches/${encodeURIComponent(id)}`),
  syncWatchlistAuction: () =>
    request<{
      total: number;
      checked: number;
      volume_ratio_count: number;
      status: "empty" | "not_ready" | "unavailable" | "partial" | "complete";
      results: Array<{ id: number; stock_name: string; status: string }>;
    }>(
      "/api/watchlist/sync-auction",
      { method: "POST" }
    ),
  addWatchlist: (payload: {
    stock_code: string;
    stock_name: string;
    sector: string;
    board_position: string;
    prev_close: number;
    float_cap_yi: number;
    trigger_mode: string;
    reason_tag?: string;
  }) =>
    request("/api/watchlist", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateWatchlist: (id: number, payload: { trigger_mode?: string; is_active?: boolean }) =>
    request(`/api/watchlist/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteWatchlist,

  getPositions: () =>
    request<{ total_market_value: number | null; total_float_pnl: number | null; items: OpenPosition[] }>(
      "/api/positions"
    ),
  openPosition: (payload: {
    stock_code: string;
    stock_name: string;
    buy_price: number;
    shares: number;
    prev_close: number;
    was_sealed_yesterday?: boolean;
    board_position?: string;
    trigger_mode?: string;
    force_override?: boolean;
  }) =>
    request<{ id: number; is_disciplined: boolean; violation_reason: string | null }>(
      "/api/positions",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  closePosition: (id: number, sell_price: number, was_broken_board = false) =>
    request<{ trade_id: number; net_pnl: number; pnl_pct: number; fee_total: number }>(
      `/api/positions/${id}/close`,
      {
        method: "POST",
        body: JSON.stringify({ sell_price, was_broken_board }),
      }
    ),

  getTrades: () => request<{ items: TradeLogItem[] }>("/api/trades"),
  getTradeAnalytics: () => request<TradeAnalytics>("/api/trades/analytics"),

  getNews: (eventType?: string) =>
    request<{ items: NewsEventItem[] }>(
      eventType ? `/api/news?event_type=${encodeURIComponent(eventType)}` : "/api/news"
    ),
  syncLiveNews: () =>
    request<{
      status?: string;
      codes_checked: string[];
      fetched_announcements: number;
      fetched_fast_news: number;
      inserted_announcements: number;
      inserted_fast_news: number;
    }>("/api/news/sync", { method: "POST" }),

  getAlertHistory: () => request<{ items: AlertHistoryItem[] }>("/api/alerts/history"),
  getVapidPublicKey: () => request<{ public_key: string }>("/api/push/vapid-public-key"),
  getPushSubscriptions: () => request<{ items: PushSubItem[] }>("/api/push/subscriptions"),
  createPushSubscription: (payload: {
    channel_type: string;
    endpoint: string;
    strategy?: string;
    important_only?: boolean;
    news_keywords?: string[];
    p256dh?: string;
    auth?: string;
    device_label: string;
    sub_levels?: Record<string, boolean>;
    dnd_enabled?: boolean;
    dnd_start?: string;
    dnd_end?: string;
  }) =>
    request("/api/push/subscriptions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updatePushSubscription: (
    id: number,
    payload: {
      sub_levels?: Record<string, boolean>;
      dnd_enabled?: boolean;
      dnd_start?: string;
      dnd_end?: string;
      strategy?: string;
      important_only?: boolean;
      news_keywords?: string[];
      is_active?: boolean;
    }
  ) =>
    request(`/api/push/subscriptions/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deletePushSubscription: (id: number) =>
    request(`/api/push/subscriptions/${id}`, {
      method: "DELETE",
    }),
  sendTestPush: () =>
    request<{ alert_id?: number; channels: string[]; errors?: string[]; status: string }>(
      "/api/push/test",
      { method: "POST" }
    ),
};
