"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle, ExternalLink, Flame, ShieldAlert, Tag } from "lucide-react";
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

  const load = useCallback(async (filterType: string) => {
    setLoading(true);
    try {
      const res = await api.getNews(filterType || undefined);
      setItems(res.items);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load(tab);
  }, [tab, load]);

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-bold tracking-tight text-slate-900">公告排雷与主线题材溯源</h1>
        <p className="text-xs text-slate-500 mt-0.5">
          按「法定公告（巨潮/交易所）&gt; 权威快讯（东财/财联社）」优先级去重合并 · 每条消息 100% 标注来源与原文直达链接
        </p>
      </div>

      {/* Filter Tabs */}
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.id || "all"}
            type="button"
            onClick={() => setTab(t.id)}
            className={`px-3.5 py-1.5 rounded-xl text-xs font-semibold transition-colors cursor-pointer ${
              tab === t.id
                ? "bg-red-600 text-white"
                : "bg-white border border-slate-200 text-slate-600 hover:bg-slate-50"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="space-y-3 animate-pulse">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-28 rounded-xl bg-white border border-slate-200" />
          ))}
        </div>
      ) : (
        <div className="space-y-3">
          {items.map((ev) => {
            const isRisk = ev.event_type === "ANNOUNCEMENT_RISK";
            const isReason = ev.event_type === "LIMIT_UP_REASON";
            return (
              <article
                key={ev.id}
                className={`card-surface p-4 space-y-2 ${
                  isRisk ? "border-l-4 border-l-red-600" : ""
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {isRisk ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-red-600 text-white text-[11px] font-bold">
                        <ShieldAlert className="w-3 h-3" /> 公告排雷
                      </span>
                    ) : isReason ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-100 text-amber-800 text-[11px] font-bold">
                        <Tag className="w-3 h-3" /> 涨停归因
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-900 text-white text-[11px] font-bold">
                        <Flame className="w-3 h-3" /> 题材催化
                      </span>
                    )}

                    {ev.stock_name && (
                      <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-800 text-xs font-semibold">
                        {ev.stock_name}{" "}
                        <span className="font-num font-normal text-slate-500">{ev.stock_code}</span>
                      </span>
                    )}

                    {ev.risk_tags.map((tag) => (
                      <span
                        key={tag}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-red-50 text-red-700 border border-red-200 text-[11px] font-semibold"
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

                {/* Mandatory 4-Field Provenance Footer (PRD 11.2) */}
                <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-slate-500">
                    来源：<strong className="text-slate-700">{ev.source_name}</strong> ·{" "}
                    <span className="font-num">{fmtTimeShort(ev.published_at)}</span>
                  </span>
                  <a
                    href={ev.origin_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-red-600 font-semibold hover:underline"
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
