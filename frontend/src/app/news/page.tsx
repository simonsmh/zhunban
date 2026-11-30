"use client";

import React, { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, ExternalLink, Flame, RefreshCw, ShieldAlert, Tag } from "lucide-react";
import { api } from "@/lib/api";
import { fmtTimeShort } from "@/lib/format";
import type { NewsEventItem } from "@/lib/types";

const TABS = [
  { id: "", label: "全部消息" },
  { id: "ANNOUNCEMENT_RISK", label: "公告排雷（法定披露）" },
  { id: "CATALYST_NEWS", label: "盘中快讯与题材催化" },
  { id: "LIMIT_UP_REASON", label: "涨停归因标签" },
];

export default function NewsPage() {
  const [tab, setTab] = useState("");
  const [items, setItems] = useState<NewsEventItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const res = await api.getNews(tab || undefined);
        if (!cancelled) setItems(res.items);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [tab]);

  const handleTabChange = (nextTab: string) => {
    if (nextTab !== tab) {
      setLoading(true);
      setTab(nextTab);
    }
  };

  const handleSyncLive = async () => {
    setSyncing(true);
    setSyncMsg(null);
    try {
      const st = await api.syncLiveNews();
      const res = await api.getNews(tab || undefined);
      setItems(res.items);
      setSyncMsg(
        `已同步东方财富实时数据：拉取公告 ${st.fetched_announcements} 条（新增 ${st.inserted_announcements}）、7×24快讯 ${st.fetched_fast_news} 条（新增 ${st.inserted_fast_news}）`
      );
      setTimeout(() => setSyncMsg(null), 6000);
    } finally {
      setSyncing(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-extrabold tracking-tight text-slate-900">公告排雷与主线题材溯源</h1>
          <p className="text-xs text-slate-500 mt-1">
            按「法定公告（巨潮/交易所）&gt; 权威快讯（东财/财联社）」优先级去重合并 · 每条消息 100% 标注来源与原文直达链接
          </p>
        </div>
        <button
          id="btn-sync-live-news"
          type="button"
          disabled={syncing}
          onClick={handleSyncLive}
          className="btn-tactile inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-slate-900 text-white text-xs font-bold hover:bg-slate-800 cursor-pointer disabled:opacity-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} />
          <span>{syncing ? "同步中..." : "同步东财实时公告与快讯"}</span>
        </button>
      </div>

      {syncMsg && (
        <div className="flex items-center gap-2 rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2.5 text-xs font-semibold text-emerald-800 animate-enter">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{syncMsg}</span>
        </div>
      )}

      {/* Segmented Filter Tabs */}
      <div className="flex overflow-x-auto max-w-full gap-1.5 p-1 rounded-xl bg-white border border-slate-200/80 shadow-2xs">
        {TABS.map((t) => (
          <button
            key={t.id || "all"}
            type="button"
            onClick={() => handleTabChange(t.id)}
            className={`btn-tactile shrink-0 px-3 sm:px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
              tab === t.id
                ? "bg-slate-900 text-white shadow-xs"
                : "text-slate-600 hover:text-slate-900 hover:bg-slate-50"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="space-y-3 animate-pulse">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-28 rounded-2xl bg-white border border-slate-200" />
          ))}
        </div>
      ) : (
        <div className="space-y-3.5">
          {items.map((ev) => {
            const isRisk = ev.event_type === "ANNOUNCEMENT_RISK";
            const isReason = ev.event_type === "LIMIT_UP_REASON";
            return (
              <article
                key={ev.id}
                className={`card-surface card-surface-hover p-5 space-y-2.5 ${
                  isRisk ? "bg-red-50/30" : ""
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {isRisk ? (
                      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md bg-red-600 text-white text-[11px] font-bold">
                        <ShieldAlert className="w-3 h-3" /> 公告排雷
                      </span>
                    ) : isReason ? (
                      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md bg-amber-100 text-amber-800 text-[11px] font-bold">
                        <Tag className="w-3 h-3" /> 涨停归因
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md bg-slate-900 text-white text-[11px] font-bold">
                        <Flame className="w-3 h-3" /> 题材催化
                      </span>
                    )}

                    {ev.stock_name && (
                      <span className="px-2.5 py-0.5 rounded-md bg-slate-100 text-slate-800 text-xs font-bold">
                        {ev.stock_name}{" "}
                        <span className="font-num font-normal text-slate-500">{ev.stock_code}</span>
                      </span>
                    )}

                    {ev.risk_tags.map((tag) => (
                      <span
                        key={tag}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-red-50 text-red-700 border border-red-200/80 text-[11px] font-semibold"
                      >
                        <AlertTriangle className="w-3 h-3" /> {tag}
                      </span>
                    ))}
                  </div>

                  <span className="text-[11px] text-slate-400 font-num">
                    优先级 P{ev.priority} · {fmtTimeShort(ev.published_at)}
                  </span>
                </div>

                <h2 className="text-sm font-bold text-slate-900 leading-snug">{ev.title}</h2>
                {ev.summary && <p className="text-xs text-slate-600 leading-relaxed">{ev.summary}</p>}

                <div className="pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-slate-500">
                    来源：<strong className="text-slate-800">{ev.source_name}</strong> ·{" "}
                    <span className="font-num">{fmtTimeShort(ev.published_at)}</span>
                  </span>
                  <a
                    href={ev.origin_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-red-600 font-bold hover:underline"
                  >
                    直达原文核验 <ExternalLink className="w-3.5 h-3.5" />
                  </a>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
