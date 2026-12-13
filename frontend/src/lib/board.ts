"use client";

import { useEffect } from "react";
import type { Etfs } from "./investing";
import { useResource } from "./resource";

export function useBoard(enabled = true) {
  const resource = useResource<Etfs>(enabled ? "/api/etfs" : "");
  const { data, busy, refresh, error } = resource;
  useEffect(() => {
    if (error || busy || !data?.refreshing) return;
    const timer = window.setTimeout(() => { if (!document.hidden) void refresh(); }, 3500);
    return () => clearTimeout(timer);
  }, [data, error, busy, refresh]);
  return resource;
}
