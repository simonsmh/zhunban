"use client";

import React from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowUpRight,
  Flame,
  Layers,
  ShieldCheck,
  ShieldOff,
  TrendingDown,
  Zap,
} from "lucide-react";
import { useMarket } from "@/components/MarketProvider";
import { EmotionGauge } from "@/components/EmotionGauge";
import { IntradayChart } from "@/components/IntradayChart";
import {
  fmtCurrency,
  fmtInt,
  fmtNumber,
  fmtSignedPct,
  isMissing,
  MISSING_TEXT,
  pctColorClass,
} from "@/lib/format";

export default function HomePage() {
  const { overview, loading } = useMarket();

  if (loading || !overview) {
    return (
      <div className="space-y-4 animate-pulse">
        <div className="h-24 rounded-xl bg-white border border-slate-200" />
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="h-64 rounded-xl bg-white border border-slate-200" />
          <div className="lg:col-span-2 h-64 rounded-xl bg-white border border-slate-200" />
        </div>
      </div>
    );
  }

  const shIndex = overview.indices[0];
  const isShUp = (shIndex?.pct_change ?? 0) >= 0;
  const totalBreadth = (overview.up_count ?? 0) + (overview.down_count ?? 0);
  const upRatioPct = totalBreadth > 0 && overview.up_count !== null ? (overview.up_count / totalBreadth) * 100 : 50;

  return (
    <div className="space-y-5">
      {/* Page Title (single H1 for SEO/a11y) */}
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-900">市场情绪与大盘风控总览</h1>
          <p className="text-xs text-slate-500 mt-0.5">
            主板（10cm）非 ST 打板监控 · 统计口径与 P0 大盘总闸门严格一致 · 最近更新{" "}
            <span className="font-num">{overview.updated_at}</span>
          </p>
        </div>
        <Link
          href="/watchlist"
          className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1.5 rounded-lg bg-red-600 text-white hover:bg-red-700 transition-colors"
        >
          <span>进入预案与盘中指令</span>
          <ArrowUpRight className="w-3.5 h-3.5" />
        </Link>
      </div>

      {/* 1. Top Indices + Turnover Strip (PRD 10.1 #1 & #2) */}
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {overview.indices.map((idx) => (
          <div key={idx.code} className="card-surface p-3.5">
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span className="font-medium text-slate-700">{idx.name}</span>
              <span className="font-num text-[11px] text-slate-400">{idx.code}</span>
            </div>
            <div className={`mt-1.5 font-num text-xl font-bold ${pctColorClass(idx.pct_change)}`}>
              {fmtNumber(idx.price, 2)}
            </div>
            <div className={`mt-0.5 font-num text-xs font-semibold ${pctColorClass(idx.pct_change)}`}>
              {fmtSignedPct(idx.pct_change, 2)}
            </div>
          </div>
        ))}

        <div className="card-surface p-3.5">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-medium text-slate-700">两市成交额</span>
            <span className="text-[11px] text-slate-400">沪深不含北交</span>
          </div>
          <div
            className={`mt-1.5 font-num text-xl font-bold ${
              isMissing(overview.turnover_trillion) ? "text-slate-400 text-base" : "text-slate-900"
            }`}
          >
            {fmtNumber(overview.turnover_trillion, 2, " 万亿")}
          </div>
          <div className="mt-0.5 text-xs text-slate-500">
            昨涨停今均溢价{" "}
            <span className={`font-num font-semibold ${pctColorClass(overview.yesterday_lu_avg_pct)}`}>
              {fmtSignedPct(overview.yesterday_lu_avg_pct, 2)}
            </span>
          </div>
        </div>
      </section>

      {/* 2. Emotion Gauge + Market Breadth & P0 Gate (PRD 10.1 #3, #4, #5, #6) */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        {/* Emotion Gauge & Position Caps */}
        <div className="lg:col-span-5 card-surface p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-900">情绪温度仪表盘</h2>
            <span
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-semibold ${
                overview.risk.risk_p0_veto
                  ? "bg-red-50 text-red-700 border border-red-200"
                  : "bg-emerald-50 text-emerald-700 border border-emerald-200"
              }`}
            >
              {overview.risk.risk_p0_veto ? (
                <>
                  <ShieldOff className="w-3.5 h-3.5" /> P0 否决冻结
                </>
              ) : (
                <>
                  <ShieldCheck className="w-3.5 h-3.5" /> P0 闸门放行
                </>
              )}
            </span>
          </div>

          <EmotionGauge
            temp={overview.emotion_temp}
            cycleCode={overview.risk.cycle_code}
            cycleLabel={overview.risk.cycle_label}
          />

          <div className="grid grid-cols-2 gap-2.5 pt-3 border-t border-slate-100">
            <div className="rounded-lg bg-slate-50 px-3 py-2">
              <div className="text-[11px] text-slate-500">总仓位上限</div>
              <div className="font-num text-base font-bold text-slate-900">
                ≤ {overview.risk.total_pos_cap}%
              </div>
            </div>
            <div className="rounded-lg bg-red-50/70 px-3 py-2">
              <div className="text-[11px] text-red-700">有效单票上限</div>
              <div className="font-num text-base font-bold text-red-600">
                ≤ {overview.account.effective_single_cap}%
              </div>
            </div>
          </div>
          <p className="mt-2.5 text-xs text-slate-600 leading-relaxed">
            {overview.risk.strategy_advice}
          </p>
        </div>

        {/* Market Breadth + Intraday Chart */}
        <div className="lg:col-span-7 card-surface p-4 flex flex-col justify-between gap-4">
          <div className="grid grid-cols-3 gap-3">
            <div className="rounded-xl bg-slate-50 p-3">
              <div className="text-[11px] text-slate-500">涨停 / 跌停（非ST）</div>
              <div className="mt-1 font-num text-lg font-bold flex items-baseline gap-1.5">
                <span className={isMissing(overview.limit_up_count) ? "text-slate-400 text-xs" : "text-red-600"}>
                  {fmtInt(overview.limit_up_count)}
                </span>
                <span className="text-slate-300">/</span>
                <span
                  className={
                    isMissing(overview.limit_down_count)
                      ? "text-slate-400 text-xs"
                      : (overview.limit_down_count ?? 0) >= 12
                        ? "text-red-700 underline decoration-red-400"
                        : "text-emerald-600"
                  }
                >
                  {fmtInt(overview.limit_down_count)}
                </span>
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">跌停 ≥ 12 触发核按钮防守</div>
            </div>

            <div className="rounded-xl bg-slate-50 p-3">
              <div className="text-[11px] text-slate-500">封板率 / 炸板率</div>
              <div className="mt-1 font-num text-lg font-bold flex items-baseline gap-1.5">
                <span className={isMissing(overview.seal_rate) ? "text-slate-400 text-xs" : "text-slate-900"}>
                  {fmtNumber(overview.seal_rate, 1, "%")}
                </span>
                <span className="text-slate-300">/</span>
                <span
                  className={
                    isMissing(overview.broken_rate)
                      ? "text-slate-400 text-xs"
                      : (overview.broken_rate ?? 0) > 35
                        ? "text-red-600"
                        : "text-slate-600"
                  }
                >
                  {fmtNumber(overview.broken_rate, 1, "%")}
                </span>
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">炸板率 &gt; 35% 触发 P0 否决</div>
            </div>

            <div className="rounded-xl bg-slate-50 p-3">
              <div className="text-[11px] text-slate-500">涨家数 / 跌家数</div>
              <div className="mt-1 font-num text-base font-bold flex items-baseline gap-1">
                <span className={isMissing(overview.up_count) ? "text-slate-400 text-xs" : "text-red-600"}>
                  {fmtInt(overview.up_count)}
                </span>
                <span className="text-slate-300">/</span>
                <span className={isMissing(overview.down_count) ? "text-slate-400 text-xs" : "text-emerald-600"}>
                  {fmtInt(overview.down_count)}
                </span>
              </div>
              <div className="mt-1.5 h-1.5 w-full rounded-full bg-emerald-500/80 overflow-hidden">
                <div
                  className="h-full bg-red-500 transition-all duration-300"
                  style={{ width: `${isMissing(overview.up_count) ? 0 : upRatioPct}%` }}
                />
              </div>
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <span className="text-xs font-semibold text-slate-700">上证指数日内分时（Lightweight Charts）</span>
              <span className="text-[11px] text-slate-400">剔除 ST 与全天一字板口径</span>
            </div>
            <IntradayChart data={overview.intraday_series} isPositive={isShUp} />
          </div>
        </div>
      </section>

      {/* 3. Four-Grid Core Modules (PRD 10.1 #7-#10: 竞价 / 连板 / 主线 / 亏钱) */}
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5">
        <Link href="/watchlist" className="card-surface card-surface-hover p-4 block">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-semibold text-slate-700 flex items-center gap-1.5">
              <Zap className="w-3.5 h-3.5 text-red-600" /> 09:25 竞价预案
            </span>
            <ArrowUpRight className="w-3.5 h-3.5 text-slate-400" />
          </div>
          <div className="mt-2 font-num text-2xl font-bold text-slate-900">
            {overview.auction_valid_count}{" "}
            <span className="text-sm font-normal text-slate-400">/ {overview.auction_total_count} 只有效</span>
          </div>
          <p className="mt-1 text-[11px] text-slate-500">已自动剔除一字板与低开 &lt; -3% 弱势股</p>
        </Link>

        <div className="card-surface p-4">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-semibold text-slate-700 flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-amber-600" /> 连板高度
            </span>
            <span className="text-[11px] text-slate-400">2板+ {fmtInt(overview.streak_2plus_count, "家")}</span>
          </div>
          <div
            className={`mt-2 font-num text-2xl font-bold ${
              isMissing(overview.max_streak) ? "text-slate-400 text-base" : "text-red-600"
            }`}
          >
            {isMissing(overview.max_streak) ? MISSING_TEXT : `${overview.max_streak} 连板`}
          </div>
          <p className="mt-1 text-[11px] text-slate-500">聚焦主线首板与 1 进 2 换手晋级</p>
        </div>

        <div className="card-surface p-4">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-semibold text-slate-700 flex items-center gap-1.5">
              <Flame className="w-3.5 h-3.5 text-red-600" /> 最强主线
            </span>
            <span className="text-[11px] text-slate-400">{overview.top_sector_source}</span>
          </div>
          <div
            className={`mt-2 text-xl font-bold ${
              isMissing(overview.top_sector) ? "text-slate-400 text-base" : "text-slate-900"
            }`}
          >
            {overview.top_sector ?? MISSING_TEXT}
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            板块涨停{" "}
            <span className="font-num font-semibold text-red-600">
              {fmtInt(overview.top_sector_count, " 家")}
            </span>
          </p>
        </div>

        <div className="card-surface p-4">
          <div className="flex items-center justify-between text-xs text-slate-500">
            <span className="font-semibold text-slate-700 flex items-center gap-1.5">
              <TrendingDown className="w-3.5 h-3.5 text-emerald-600" /> 亏钱效应（大面）
            </span>
            <span className="text-[11px] text-slate-400">跌停 {fmtInt(overview.limit_down_count, "家")}</span>
          </div>
          <div
            className={`mt-2 font-num text-2xl font-bold ${
              isMissing(overview.big_loss_count)
                ? "text-slate-400 text-base"
                : (overview.big_loss_count ?? 0) >= 15
                  ? "text-red-600"
                  : "text-slate-900"
            }`}
          >
            {fmtInt(overview.big_loss_count, " 家")}
          </div>
          <p className="mt-1 text-[11px] text-slate-500 truncate" title={overview.big_loss_definition}>
            {overview.big_loss_definition}
          </p>
        </div>
      </section>

      {/* 4. Consecutive Ladder + Holdings & Trade Summary (PRD 10.1 #11 & 8.2) */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-7 card-surface p-4">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-bold text-slate-900">连板天梯与板块梯队</h2>
            <span className="text-[11px] text-slate-400">{overview.top_sector_source}</span>
          </div>
          {overview.ladder.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-400">{MISSING_TEXT}</div>
          ) : (
            <div className="space-y-2.5">
              {overview.ladder.map((tier) => (
                <div
                  key={tier.streak}
                  className="flex items-center gap-3 py-2 border-b border-slate-100 last:border-0"
                >
                  <span className="font-num w-14 shrink-0 text-center text-xs font-bold py-1 rounded-md bg-red-50 text-red-700 border border-red-200">
                    {tier.streak} 连板
                  </span>
                  <div className="flex flex-wrap gap-2">
                    {tier.stocks.map((st) => (
                      <span
                        key={st.code}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-50 border border-slate-200 text-xs"
                      >
                        <span className="font-semibold text-slate-900">{st.name}</span>
                        <span className="font-num text-[11px] text-slate-400">{st.code}</span>
                        <span className="text-[11px] text-red-600/80">{st.sector}</span>
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="lg:col-span-5 card-surface p-4 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-sm font-bold text-slate-900">实盘账户绩效概览</h2>
              <Link href="/portfolio" className="text-xs font-medium text-red-600 hover:underline">
                查看归因明细 →
              </Link>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="rounded-xl bg-slate-50 p-3">
                <div className="text-[11px] text-slate-500">已实现净盈亏（扣费后）</div>
                <div
                  className={`mt-1 font-num text-lg font-bold ${pctColorClass(
                    overview.trade_summary.total_net_pnl
                  )}`}
                >
                  {fmtCurrency(overview.trade_summary.total_net_pnl, true)}
                </div>
              </div>
              <div className="rounded-xl bg-slate-50 p-3">
                <div className="text-[11px] text-slate-500">实盘胜率</div>
                <div className="mt-1 font-num text-lg font-bold text-slate-900">
                  {fmtNumber(overview.trade_summary.win_rate, 1, "%")}
                </div>
              </div>
              <div className="rounded-xl bg-slate-50 p-3">
                <div className="text-[11px] text-slate-500">单笔均盈亏</div>
                <div
                  className={`mt-1 font-num text-base font-bold ${pctColorClass(
                    overview.trade_summary.avg_pnl
                  )}`}
                >
                  {fmtCurrency(overview.trade_summary.avg_pnl, true)}
                </div>
              </div>
              <div className="rounded-xl bg-slate-50 p-3">
                <div className="text-[11px] text-slate-500">最新滚动 20 笔 EV</div>
                <div
                  className={`mt-1 font-num text-base font-bold ${pctColorClass(
                    overview.trade_summary.latest_rolling_ev
                  )}`}
                >
                  {fmtSignedPct(overview.trade_summary.latest_rolling_ev, 2)}
                </div>
              </div>
            </div>
          </div>

          {overview.trade_summary.sample_warning && (
            <div className="mt-3 flex items-start gap-2 rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-600" />
              <span>{overview.trade_summary.sample_warning_text}</span>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
