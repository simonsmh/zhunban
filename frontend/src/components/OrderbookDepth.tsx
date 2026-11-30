"use client";

import React from "react";
import type { OrderbookLevel } from "@/lib/types";

interface OrderbookDepthProps {
  bids?: OrderbookLevel[];
  asks?: OrderbookLevel[];
  source?: string;
  quoteTime?: string;
}

const SOURCE_LABELS: Record<string, string> = {
  eastmoney_l5: "东财五档",
  tencent_l5: "腾讯五档",
  sina_l5: "新浪五档",
  simulated_l5: "演练五档",
};

export function OrderbookDepth({ bids, asks, source, quoteTime }: OrderbookDepthProps) {
  if (!bids?.length && !asks?.length) return null;

  const maxWan = Math.max(
    1,
    ...(bids || []).map((b) => b.amount_wan),
    ...(asks || []).map((a) => a.amount_wan)
  );

  return (
    <div className="mt-3 pt-3 border-t border-slate-100">
      <div className="flex items-center justify-between text-[11px] text-slate-500 mb-2">
        <span className="font-semibold text-slate-700">五档实时盘口深度（买一~买五 / 卖一~卖五）</span>
        <span className="font-num text-slate-400">
          {SOURCE_LABELS[source || ""] || source || "快照"} {quoteTime ? `· ${quoteTime}` : ""}
        </span>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-[11px]">
        {/* Bids (Buy 1..5) */}
        <div className="metric-well p-2.5 space-y-1">
          <div className="flex justify-between text-[10px] font-semibold text-slate-400 pb-1 border-b border-slate-200/70">
            <span>买盘档位</span>
            <span>委托价</span>
            <span>手数 / 金额</span>
          </div>
          {(bids || []).slice(0, 5).map((lv, idx) => {
            const widthPct = Math.min(100, (lv.amount_wan / maxWan) * 100);
            return (
              <div key={`b-${idx}`} className="relative flex items-center justify-between py-0.5 px-1 rounded overflow-hidden">
                <div
                  className="absolute inset-y-0 left-0 bg-red-500/10 rounded-r transition-all duration-300"
                  style={{ width: `${widthPct}%` }}
                />
                <span className="relative z-10 text-slate-500 font-medium">买{idx + 1}</span>
                <span className="relative z-10 font-num font-bold text-red-600">
                  {lv.price > 0 ? lv.price.toFixed(2) : "—"}
                </span>
                <span className="relative z-10 font-num text-slate-700">
                  {lv.hands > 0 ? `${lv.hands.toLocaleString()}手 · ${lv.amount_wan.toFixed(0)}万` : "—"}
                </span>
              </div>
            );
          })}
        </div>

        {/* Asks (Sell 1..5) */}
        <div className="metric-well p-2.5 space-y-1">
          <div className="flex justify-between text-[10px] font-semibold text-slate-400 pb-1 border-b border-slate-200/70">
            <span>卖盘档位</span>
            <span>委托价</span>
            <span>手数 / 金额</span>
          </div>
          {(asks || []).slice(0, 5).map((lv, idx) => {
            const widthPct = Math.min(100, (lv.amount_wan / maxWan) * 100);
            return (
              <div key={`a-${idx}`} className="relative flex items-center justify-between py-0.5 px-1 rounded overflow-hidden">
                <div
                  className="absolute inset-y-0 right-0 bg-emerald-500/10 rounded-l transition-all duration-300"
                  style={{ width: `${widthPct}%` }}
                />
                <span className="relative z-10 text-slate-500 font-medium">卖{idx + 1}</span>
                <span className="relative z-10 font-num font-bold text-emerald-700">
                  {lv.price > 0 ? lv.price.toFixed(2) : "—"}
                </span>
                <span className="relative z-10 font-num text-slate-700">
                  {lv.hands > 0 ? `${lv.hands.toLocaleString()}手 · ${lv.amount_wan.toFixed(0)}万` : "—"}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
