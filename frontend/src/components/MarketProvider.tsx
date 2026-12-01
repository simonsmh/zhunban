"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { preload } from "react-dom";
import { api, getWsUrl, marketOverviewUrl } from "@/lib/api";
import { registerServiceWorker, syncExistingPushSubscription } from "@/lib/push";
import type { MarketOverview } from "@/lib/types";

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
  switchScenario: (scenario: string) => Promise<void>;
  toasts: LiveToast[];
  dismissToast: (id: string) => void;
}

const MarketContext = createContext<MarketContextValue | null>(null);

export function MarketProvider({ children }: { children: React.ReactNode }) {
  if (typeof window === "undefined") {
    preload(marketOverviewUrl, { as: "fetch", crossOrigin: "anonymous" });
  }
  const [overview, setOverview] = useState<MarketOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [toasts, setToasts] = useState<LiveToast[]>([]);
  const retryDelayRef = useRef(1000);
  const overviewRequest = useRef({ latest: 0 });

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const refreshOverview = useCallback(async () => {
    const requests = overviewRequest.current;
    const request = ++requests.latest;
    try {
      const data = await api.getMarketOverview();
      if (request !== requests.latest) return;
      setOverview(data);
      setApiError(null);
    } catch (err) {
      if (request === requests.latest) {
        setApiError(err instanceof Error ? err.message : "无法连接到行情规则后端服务");
      }
    } finally {
      if (request === requests.latest) setLoading(false);
    }
  }, []);

  const switchScenario = useCallback(
    async (scenario: string) => {
      await api.switchScenario(scenario);
      await refreshOverview();
    },
    [refreshOverview]
  );

  useEffect(() => {
    const requests = overviewRequest.current;
    let disposed = false;
    let polling = false;
    let lastPollAt = -Infinity;
    let lastMarketFrameAt = -Infinity;
    let lastMarketCaps: string | undefined;

    const pollOverview = async () => {
      if (disposed || polling) return;
      polling = true;
      lastPollAt = performance.now();
      try {
        await refreshOverview();
      } finally {
        polling = false;
      }
    };

    void pollOverview();

    registerServiceWorker().then(() => {
      syncExistingPushSubscription();
    });

    const pollTimer = setInterval(() => {
      const now = performance.now();
      const hasFreshMarketFrames = now - lastMarketFrameAt < 10000;
      // Account and trade summaries are delivered over HTTP.
      if (now - lastPollAt >= (hasFreshMarketFrames ? 15000 : 5000)) {
        void pollOverview();
      }
    }, 5000);

    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connectWs = () => {
      if (disposed) return;
      try {
        ws = new WebSocket(getWsUrl());
        ws.onopen = () => {
          setWsConnected(true);
          retryDelayRef.current = 1000;
        };
        ws.onmessage = (evt) => {
          try {
            const msg = JSON.parse(evt.data);
            if (msg.type === "market_overview" && msg.data) {
              lastMarketFrameAt = performance.now();
              const risk = msg.data.risk;
              const caps = `${msg.data.scenario}:${risk?.total_pos_cap}:${risk?.single_pos_cap}`;
              if (lastMarketCaps !== undefined && caps !== lastMarketCaps) void pollOverview();
              lastMarketCaps = caps;
              setOverview((prev) => (prev ? { ...prev, ...msg.data } : prev));
            } else if (msg.type === "alert" && msg.data) {
              const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
              const toast: LiveToast = {
                id,
                level: msg.data.level || "P2",
                title: msg.data.title || "实时信号",
                body: msg.data.body || "",
                source_footer: msg.data.source_footer || "",
                target_url: msg.data.target_url || "/",
              };
              setToasts((prev) => [toast, ...prev].slice(0, 4));
              setTimeout(() => {
                setToasts((prev) => prev.filter((x) => x.id !== id));
              }, 8000);
            }
          } catch {
            // ignore malformed frame
          }
        };
        ws.onclose = () => {
          lastMarketFrameAt = -Infinity;
          setWsConnected(false);
          if (!disposed) {
            const delay = retryDelayRef.current;
            retryDelayRef.current = Math.min(delay * 2, 16000);
            reconnectTimer = setTimeout(connectWs, delay);
          }
        };
        ws.onerror = () => {
          ws?.close();
        };
      } catch {
        setWsConnected(false);
      }
    };

    connectWs();

    return () => {
      disposed = true;
      requests.latest++;
      clearInterval(pollTimer);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      ws?.close();
    };
  }, [refreshOverview]);

  return (
    <MarketContext.Provider
      value={{
        overview,
        loading,
        apiError,
        wsConnected,
        refreshOverview,
        switchScenario,
        toasts,
        dismissToast,
      }}
    >
      {children}
    </MarketContext.Provider>
  );
}

export function useMarket(): MarketContextValue {
  const ctx = useContext(MarketContext);
  if (!ctx) throw new Error("useMarket must be used within MarketProvider");
  return ctx;
}
