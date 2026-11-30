import type {
  AlertHistoryItem,
  KlineResponse,
  LiveQuoteLookup,
  MarketOverview,
  NewsEventItem,
  OpenPosition,
  PushSubItem,
  TradeAnalytics,
  TradeLogItem,
  WatchlistResponse,
} from "./types";

const API_BASE = (process.env.NEXT_PUBLIC_API_BASE_URL || "").replace(/\/$/, "");

export function getWsUrl(): string {
  if (process.env.NEXT_PUBLIC_WS_URL) {
    return process.env.NEXT_PUBLIC_WS_URL;
  }
  if (typeof window !== "undefined") {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.hostname;
    return `${proto}//${host}:8000/ws`;
  }
  return "ws://localhost:8000/ws";
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });

  if (!res.ok) {
    let errBody: unknown = null;
    try {
      errBody = await res.json();
    } catch {
      errBody = await res.text();
    }
    const err = new Error(`HTTP ${res.status}`) as Error & { status: number; detail: unknown };
    err.status = res.status;
    err.detail = (errBody as { detail?: unknown })?.detail ?? errBody;
    throw err;
  }
  return (await res.json()) as T;
}

export const api = {
  getMarketOverview: () => request<MarketOverview>("/api/market/overview"),
  getMarketKline: (code: string, period: "day" | "intraday", isIndex = false, limit = 80) =>
    request<KlineResponse>(
      `/api/market/kline?code=${encodeURIComponent(code)}&period=${period}&is_index=${isIndex}&limit=${limit}`
    ),
  switchScenario: (scenario: string) =>
    request<{ scenario: string }>("/api/sim/scenario", {
      method: "POST",
      body: JSON.stringify({ scenario }),
    }),
  lookupQuote: (code: string) =>
    request<LiveQuoteLookup>(`/api/quotes/lookup?code=${encodeURIComponent(code)}`),

  getWatchlist: () => request<WatchlistResponse>("/api/watchlist"),
  syncWatchlistAuction: () =>
    request<{ checked: number; results: Array<{ id: number; stock_name: string; status: string }> }>(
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
  deleteWatchlist: (id: number) =>
    request(`/api/watchlist/${id}`, {
      method: "DELETE",
    }),

  getPositions: () =>
    request<{ total_market_value: number; total_float_pnl: number; items: OpenPosition[] }>(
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
    request<{ alert_id: number; channels: string[]; errors: string[]; status: string }>(
      "/api/push/test",
      { method: "POST" }
    ),
};
