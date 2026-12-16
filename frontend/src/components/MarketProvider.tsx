"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { preload } from "react-dom";
import { usePathname } from "next/navigation";
import { api, API_BASE, getWsUrl, request } from "@/lib/api";
import { researchURL } from "@/lib/research";
import { registerServiceWorker } from "@/lib/push";
import { applyNews, invalidate, invalidateInbox, invalidateNews, markResourcesOffline, resumeResources, sessionEntry, updateSources, useResource } from "@/lib/resource";
import type { MarketOverview } from "@/lib/types";
import type { Session } from "@/lib/investing";

export interface LiveToast {
  id: string;
  level: string;
  title: string;
  body: string;
  source_footer: string;
  target_url: string;
}

interface MarketContextValue {
  overview: MarketOverview | null;
  loading: boolean;
  apiError: string | null;
  wsConnected: boolean;
  refreshOverview: () => Promise<void>;
  toasts: LiveToast[];
  dismissToast: (id: string) => void;
}

const MarketContext = createContext<MarketContextValue | null>(null);
export function useSession() {
  // A direct diagnostics visit must not open a workspace or a market socket.
  // Keep an existing workspace connected when navigating from another screen.
  const path = usePathname();
  const [logEntry] = useState(path === "/logs");
  return useResource<Session>(logEntry && path === "/logs" ? "" : "/api/session", 60000);
}

function newer(next: MarketOverview, prev: MarketOverview | null) {
  return !prev?.observed_at || next.observed_at >= prev.observed_at;
}

export function MarketProvider({ children }: { children: React.ReactNode }) {
  // Fetch identity and, on the overview route, only the permitted first-paint fields.
  const path = usePathname();
  const [entry] = useState(path === "/logs" ? "" : sessionEntry(path));
  if (entry) preload(API_BASE + entry, { as: "fetch", crossOrigin: "use-credentials" });
  const [overview, setOverview] = useState<MarketOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [toasts, setToasts] = useState<LiveToast[]>([]);
  const currentRequest = useRef<Promise<void> | null>(null);
  const initialIdentity = useRef<string | null>(null);
  const currentMarket = useRef<MarketOverview | null>(null);
  const apply = useCallback((data: MarketOverview) => {
    currentMarket.current = data;
    setOverview(data);
  }, []);
  const { data: session } = useSession();
  const canView = Boolean(session?.public_market || session?.account);

  const dismissToast = useCallback((id: string) => {
    setToasts(prev => prev.filter(t => t.id !== id));
  }, []);

  const refreshOverview = useCallback(() => {
    if (currentRequest.current) return currentRequest.current;
    const startedAt = currentMarket.current?.version;
    const pending = api.getMarketOverview().then(data => {
      const last = currentMarket.current;
      if (!last || (newer(data,last) && (startedAt === last.version || data.observed_at > last.observed_at))) {
        apply(data);
      } else {
        // A newer WS frame arrived while this request was pending. Only merge user attributes.
        const { private_account, account, trade_summary, auction_valid_count, auction_total_count, plan_date } = data;
        apply({ ...last, private_account, account, trade_summary, auction_valid_count, auction_total_count, plan_date });
      }
      setApiError(null);
    }).catch(() => {
      setApiError("行情连接中断，快照可能已过期");
    }).finally(() => {
      setLoading(false);
      currentRequest.current = null;
    });
    currentRequest.current = pending;
    return pending;
  }, [apply]);

  useEffect(() => {
    // The live channel can connect while the first HTTP overview still hits a
    // restarting worker. Reconcile the account fields without waiting a minute.
    if (!apiError || !canView || !wsConnected) return;
    const timer = window.setTimeout(() => {
      if (!document.hidden && navigator.onLine) void refreshOverview();
    }, 2500);
    return () => window.clearTimeout(timer);
  }, [apiError, canView, wsConnected, refreshOverview]);

  useEffect(() => {
    if (!session) return;
    const id = [session.user, session.account, session.actions, session.strategies, session.public_market].join("/");
    if (initialIdentity.current !== null && initialIdentity.current !== id) location.reload();
    initialIdentity.current = id;
  }, [session]);

  useEffect(() => {
    void registerServiceWorker();
    const reload = (e: StorageEvent) => { if (e.key === "zb:session") location.reload(); };
    const resume = (e: PageTransitionEvent) => { if (e.persisted) location.reload(); };
    window.addEventListener("storage", reload);
    window.addEventListener("pageshow", resume);
    window.addEventListener("online", resumeResources);
    window.addEventListener("offline", markResourcesOffline);
    return () => {
      window.removeEventListener("storage", reload);
      window.removeEventListener("pageshow", resume);
      window.removeEventListener("online", resumeResources);
      window.removeEventListener("offline", markResourcesOffline);
    };
  }, []);

  useEffect(() => {
    if (!canView) return;
    let disposed = false;
    let ws: WebSocket | undefined;
    let reconnect: number | undefined;
    let delay = 1000;
    let connectedBefore = false;
    let lastFullCheck = Date.now();
    const timers = new Set<number>();
    const refresh = () => { if (!document.hidden) void refreshOverview(); };
    const disconnected = () => setApiError("网络已断开，快照可能已过期");
    const onReconnect = () => {
      refresh();
      resumeResources();
    };
    const retry = () => {
      if (disposed) return;
      setWsConnected(false);
      reconnect = window.setTimeout(connect, delay);
      delay = Math.min(delay * 2, 30000);
    };
    const connect = async () => {
      if (disposed) return;
      try {
        const url = new URL(getWsUrl(), location.href);
        if (url.host !== location.host) {
          const access = await request<{ticket: string}>("/api/session/socket", {method: "POST"});
          if (disposed) return;
          ws = new WebSocket(url, ["zhunban.v1", "ticket." + access.ticket]);
        } else {
          ws = new WebSocket(url);
        }
      } catch {
        retry();
        return;
      }
      ws.onopen = () => {
        if (disposed) return;
        setWsConnected(true);
        // The first ticket request can fail during deployment, along with the
        // initial inbox and chart reads. This is also a recovery in that case.
        if (connectedBefore || delay > 1000) onReconnect();
        connectedBefore = true;
        delay = 1000;
      };
      ws.onmessage = evt => {
        if (disposed) return;
        try {
          const { type, data } = JSON.parse(evt.data);
          if (type === "market_overview" && data) {
            const current = currentMarket.current;
            if (newer(data, current)) apply({private_account:false, ...current, ...data});
          } else if (type === "market_patch" && data) {
            const current = currentMarket.current;
            if (current && current.version === data.base) {
              const updated = { ...current, ...data.fields };
              if (data.series) {
                if (data.series.keep > current.intraday_series.length) { refresh(); return; }
                updated.intraday_series = current.intraday_series.slice(0, data.series.keep).concat(data.series.append);
              }
              apply(updated);
            } else if (!current || data.fields?.version !== current.version) {
              refresh();
            }
          } else if (type === "account_changed" && data) {
            if (data.topic === "funds") invalidate("/api/etf-watch");
            if (data.topic === "watchlist" || data.topic === "portfolio") {
              invalidate("/api/watchlist");
              invalidateNews();
              if (data.topic === "portfolio") {
                for (const key of ["/api/positions", "/api/trades", "/api/trades/analytics"]) invalidate(key);
              }
              if (currentRequest.current) void currentRequest.current.then(() => { if (!disposed) refresh(); });
              else refresh();
            }
          } else if (type === "news_changed") applyNews(data);
          else if (type === "news_sources") updateSources(data);
          else if (type === "etf_changed") invalidate("/api/etfs");
          else if (type === "research_changed") invalidate(researchURL);
          else if (type === "lab_changed") invalidate("/api/research/lab");
          else if (type === "inbox_changed" && Array.isArray(data?.ids)) {
            const read = new Set(data.ids.map(String));
            setToasts(prev => prev.filter(t => !read.has(t.id)));
            invalidateInbox();
          } else if (type === "alert" && data) {
            const id = String(data.id);
            const toast: LiveToast = { ...data, id };
            const urgency = (t: LiveToast) => t.level === "P0" ? 0 : t.level === "P1" ? 1 : 2;
            setToasts(prev => [toast, ...prev.filter(t => t.id !== id)]
              .sort((a,b) => urgency(a) - urgency(b)));
            invalidateInbox();
            const timer = window.setTimeout(() => { dismissToast(id); timers.delete(timer); }, 8000);
            timers.add(timer);
          }
        } catch { /* Ignore malformed frames. HTTP refresh remains active. */ }
      };
      ws.onclose = event => {
        if (disposed) return;
        if (event.code === 1008) invalidate("/api/session");
        retry();
      };
    };
    refresh();
    connect();
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      const open = ws?.readyState === WebSocket.OPEN;
      if (open) ws?.send("ping");
      if (!open || Date.now() - lastFullCheck >= 60000) {
        lastFullCheck = Date.now();
        refresh();
      }
    }, 15000);
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("offline", disconnected);
    window.addEventListener("online", refresh);
    return () => {
      disposed = true;
      window.clearTimeout(reconnect);
      clearInterval(timer);
      timers.forEach(id => clearTimeout(id));
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("offline", disconnected);
      window.removeEventListener("online", refresh);
      ws?.close();
    };
  }, [refreshOverview, canView, dismissToast, apply]);

  return (
    <MarketContext.Provider value={{ overview, loading, apiError, wsConnected, refreshOverview, toasts, dismissToast }}>
      {children}
    </MarketContext.Provider>
  );
}

export function useMarket(): MarketContextValue {
  const ctx = useContext(MarketContext);
  if (!ctx) throw new Error("useMarket must be used within MarketProvider");
  return ctx;
}
