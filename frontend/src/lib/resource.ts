"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { request } from "./api";
import { chartBatchURL } from "./fundCharts";
import { constrainedNetwork } from "./network";
import type { News, Session } from "./investing";
import type { WatchlistItem, WatchlistResponse } from "./types";
import { readResearch, researchURL, type IncomingResearch } from "./research";

type Snapshot = { data?: unknown; tag?: string; error?: string; stamp: number; busy?: boolean };
type Resource = {
  current: Snapshot;
  pending?: Promise<void>;
  again?: boolean;
  retry?: number;
  failures?: number;
  listeners: Set<() => void>;
};

const empty: Snapshot = { stamp: 0 };
const resources = new Map<string, Resource>();
const server = () => empty;
function get(key: string): Resource {
  let r = resources.get(key);
  if (!r) {
    r = { current: empty, listeners: new Set() };
    resources.set(key, r);
  }
  return r;
}
function publish(r: Resource, patch: Partial<Snapshot>) {
  r.current = { ...r.current, ...patch };
  r.listeners.forEach((notify) => notify());
}

// Retry only transient reads with visible subscribers. Mutations are never
// replayed. The in-flight entry is shared between all components on the page.
function recover(key: string, r: Resource) {
  const delay = [1500, 4500][r.failures ?? 0];
  if (!delay || document.hidden || !navigator.onLine) return;
  r.failures = (r.failures ?? 0) + 1;
  r.retry = window.setTimeout(() => {
    r.retry = undefined;
    if (!document.hidden && navigator.onLine && r.listeners.size && r.current.error) void refresh(key);
  }, delay);
}

export function sessionEntry(path: string) {
  return path === "/" ? "/api/session/home" : "/api/session";
}

// Single flight per URL. No private snapshots in localStorage, no shared data between sign-ins.
export function refresh(key: string, changed = false): Promise<void> {
  if (!key) return Promise.resolve();
  const r = get(key);
  if (r.pending) {
    if (changed) r.again = true;
    return r.pending;
  }
  if (r.retry !== undefined) {
    // Hydration may attach several consumers just after a failed preload. Only
    // an explicit refresh or new server event should bypass its backoff.
    if (!changed) return Promise.resolve();
    window.clearTimeout(r.retry);
    r.retry = undefined;
  }
  publish(r, { busy: true });
  r.pending = (async () => {
    do {
      r.again = false;
      try {
        // Keep the validator beside its payload in memory. A superseded response updates neither.
        const batch = key === chartBatchURL;
        const prior = key === researchURL || key === "/api/research/lab" || batch ? { value: r.current.data, tag: r.current.tag } : undefined;
        const url = key === "/api/session" && !r.current.stamp ? sessionEntry(location.pathname) : key;
        // Keep the small identity request available if an older server lacks the home projection.
        const response = url !== key
          ? await request(url).catch(() => request(key))
          : await request(key, batch || ((key === researchURL || key === "/api/research/lab") && !r.listeners.size) ? { priority: "low" } : undefined, prior);
        const data = key === researchURL && response !== prior?.value ? readResearch(response as IncomingResearch) : response;
        r.failures = 0;
        // A write or newer version arrived during the read. Skip rendering the old response.
        if (!r.again) publish(r, { data, tag: prior?.tag, stamp: Date.now(), error: undefined });
      } catch (err) {
        const status = (err as { status?: number })?.status;
        if (status === 401 || status === 403) {
          publish(r, { data: undefined, tag: undefined, stamp: 0, error: "权限已变化，请重新核对账户" });
          if (key !== "/api/session") void refresh("/api/session");
        } else if (!r.again) {
          publish(r, { error: "连接中断，当前内容可能已过期" });
          if (status === 502 || status === 503 || status === 504 || (status === undefined && err instanceof TypeError)) {
            recover(key, r);
          }
        }
      }
    } while (r.again);
    r.pending = undefined;
    publish(r, { busy: false });
  })();
  return r.pending;
}
export async function warmScreen(path: string) {
  await refresh("/api/session");
  const session = get("/api/session").current.data as Session | undefined;
  if (location.pathname !== path) return;
  prepareRoute(path, session);
  // Warm only public research payloads, below the visible news and prices in request priority.
  if (!document.hidden && !constrainedNetwork()) {
    if (path === "/" || path === "/lab") prepareRoute("/research",session);
    if (path === "/" || path === "/research") prepareRoute("/lab",session);
  }
}

// Pointer, keyboard and touch intent can precede the route transition. Never prefetch account changes.
export function prepareRoute(path: string, session?: Session) {
  if (!session || (!session.public_market && !session.account)) return;
  const long = session.public_market || session.strategies.includes("long");
  const load = (key: string, age = 60_000) => {
    if (Date.now() - get(key).current.stamp >= age) void refresh(key);
  };
  if (path === "/" || path === "/news") load("/api/news");
  if (long && (path === "/" || path === "/etf")) load("/api/etfs");
  if (long && path === "/research") load(researchURL, 600_000);
  if (long && path === "/lab") load("/api/research/lab", 300_000);
}

export function invalidate(key: string) {
  const r = get(key);
  if (r.listeners.size || r.pending) void refresh(key, true);
  else r.current = { ...r.current, stamp: 0 };
}

// A single network transition can affect several consumers of one URL. Handle
// it once for the workspace, including the session before any view is mounted.
export function resumeResources() {
  for (const key of resources.keys()) if (key) invalidate(key);
}

export function markResourcesOffline() {
  for (const [key, r] of resources) {
    if (key && r.listeners.size) publish(r, { error: "网络已断开，当前内容可能已过期" });
  }
}

// Only a matching receipt can remove a plan immediately. A forced refresh also
// supersedes any GET started before the write. For a lost receipt or 404, let
// the new list decide whether the original row still needs a warning.
export async function reconcileWatchlistRemoval(plan: WatchlistItem, confirmed: boolean) {
  const key = "/api/watchlist";
  const r = get(key);
  const current = () => r.current.data as WatchlistResponse | undefined;
  const same = (row: WatchlistItem) =>
    row.id === plan.id && row.stock_code === plan.stock_code && row.trade_date === plan.trade_date;
  if (!confirmed) {
    await refresh(key, true);
    return current()?.items.some(same) ?? false;
  }
  const data = current();
  if (data?.items.some(same)) publish(r, { data: { ...data, items: data.items.filter(row => !same(row)) } });
  void refresh(key, true);
  return false;
}

// New public headlines arrive after commit. Keep account-specific announcements and the same
// ordering/250-row budget as the endpoint. The normal refresh clock still repairs missed frames.
export function applyNews(update?: Partial<News>) {
  const pending = update?.items;
  if (!Array.isArray(pending) || !pending.length || pending.length > 24 ||
      pending.some(x => x?.priority !== 2 || x.event_type !== "CATALYST_NEWS" || !Number.isSafeInteger(x.id))) {
    invalidateNews();
    return;
  }
  const resource = resources.get("/api/news");
  const last = resource?.current.data as News | undefined;
  if (!resource || !last) {
    if (resource?.pending) resource.again = true;
    return;
  }
  const order = (a: News["items"][number], b: News["items"][number]) =>
    a.published_at === b.published_at ? b.id - a.id : a.published_at < b.published_at ? 1 : -1;
  const byId = new Map(last.items.map(item => [item.id, item]));
  for (const item of pending) {
    if (byId.get(item.id)?.priority === 1) { invalidateNews(); return; }
    byId.set(item.id, item);
  }
  const sorted = Array.from(byId.values()).sort(order);
  const retained = sorted.filter(item => item.priority === 1);
  const items = retained.concat(sorted.filter(item => item.priority !== 1).slice(0, 250 - retained.length)).sort(order);
  // Do not allow a slower HTTP response to roll back a newer headline, even on reconnect.
  if (resource.pending) resource.again = true;
  publish(resource, { data: { items, sources: update?.sources ?? last.sources } });
  for (const item of pending) {
    const single = resources.get("/api/news?event_id=" + item.id);
    if (single?.current.data) {
      if (single.pending) single.again = true;
      publish(single, { data: { items: [item], sources: update?.sources ?? last.sources } });
    }
  }
}

export function updateSources(sources: News["sources"]) {
  const resource = resources.get("/api/news");
  const feed = resource?.current.data as News | undefined;
  if (!resource || !sources) return;
  if (resource.pending) resource.again = true;
  if (feed) publish(resource, { data: { ...feed, sources } });
}

export function invalidateNews() {
  for (const key of resources.keys()) {
    if (key === "/api/news" || key.startsWith("/api/news?event_id=")) invalidate(key);
  }
}

export function invalidateInbox() {
  for (const key of resources.keys()) {
    if (key === "/api/alerts/unread" || key.startsWith("/api/alerts/history")) invalidate(key);
  }
}

export async function readAlerts(ids: number[]) {
  if (!ids.length) return;
  await request("/api/alerts/read", { method: "POST", body: JSON.stringify({ ids }), keepalive: true });
  invalidateInbox();
}

export function useResource<T>(key: string, interval = 60000) {
  const subscribe = useCallback((notify: () => void) => {
    const r = get(key);
    r.listeners.add(notify);
    return () => { r.listeners.delete(notify); };
  }, [key]);
  const read = useCallback(() => get(key).current, [key]);
  const snapshot = useSyncExternalStore(subscribe, read, server);
  useEffect(() => {
    if (!key) return;
    const check = () => {
      if (!document.hidden && Date.now() - get(key).current.stamp >= interval) void refresh(key);
    };
    check();
    const timer = window.setInterval(check, Math.min(interval, 15000));
    document.addEventListener("visibilitychange", check);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [key, interval]);
  const reload = useCallback(() => refresh(key, true), [key]);
  return { ...snapshot, data: snapshot.data as T | undefined, refresh: reload };
}

// Preserve local table filters on client navigation. Reloading or switching accounts clears them.
const views = new Map<string, unknown>();
export function useView<T>(key: string, initial: T) {
  const [state, set] = useState<T>(() => (views.get(key) as T | undefined) ?? initial);
  const update = useCallback((next: T) => { views.set(key, next); set(next); }, [key]);
  return [state, update] as const;
}
