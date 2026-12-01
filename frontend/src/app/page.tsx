"use client";

import React, { useMemo, useState } from "react";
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
import { LocalKlineChart } from "@/components/LocalKlineChart";
import type { KlineResponse } from "@/lib/types";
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
  const { overview, loading, apiError, refreshOverview } = useMarket();
  const [selectedIndexCode, setSelectedIndexCode] = useState("000001");
  const intradaySeries = overview?.intraday_series;
  const intradaySource = overview?.intraday_source;
  const intradayPrevClose = overview?.intraday_prev_close;
  const shanghaiChart = useMemo<KlineResponse | undefined>(() => {
    if (!intradaySource || !intradaySeries?.length) return undefined;
    const points = intradaySeries.flatMap(({ label, value, vwap, volume }) =>
      label && vwap !== undefined && volume !== undefined
        ? [{ time: label, price: value, vwap, volume }]
        : [],
    );
    if (!points.length) return undefined;
    return {
      code: "000001",
      name: "上证指数",
      period: "intraday",
      source: intradaySource,
      status: "OK",
      prev_close: intradayPrevClose ?? null,
      limit_up_price: null,
      bars: [],
      intraday: points,
    };
  }, [intradaySeries, intradaySource, intradayPrevClose]);

  if (loading) {
    return (
      <div className="space-y-4 animate-pulse">
        <div className="h-24 rounded-2xl bg-white border border-slate-200" />
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="h-64 rounded-2xl bg-white border border-slate-200" />
          <div className="lg:col-span-2 h-64 rounded-2xl bg-white border border-slate-200" />
        </div>
      </div>
    );
  }

  if (!overview) {
    return (
      <div className="card-surface p-6 sm:p-8 max-w-xl mx-auto mt-6 text-center space-y-4">
        <div className="w-11 h-11 rounded-2xl bg-red-50 text-red-600 flex items-center justify-center mx-auto">
          <AlertTriangle className="w-5 h-5" />
        </div>
        <div className="space-y-1.5">
          <h1 className="text-base font-bold text-slate-900">未检测到后端行情与规则引擎连接</h1>
          <p className="text-xs text-slate-500 leading-relaxed">
            当前前端已就绪，但未能访问后端 API（{apiError || "请求超时或未配置"}）。若部署在 Vercel，请在
            Project Settings → Environment Variables 中配置{" "}
            <code className="font-num bg-slate-100 px-1.5 py-0.5 rounded text-slate-700">
              NEXT_PUBLIC_API_BASE_URL
            </code>{" "}
            与{" "}
            <code className="font-num bg-slate-100 px-1.5 py-0.5 rounded text-slate-700">
              NEXT_PUBLIC_WS_URL
            </code>{" "}
            指向 Northflank FastAPI 地址并重新部署。
          </p>
        </div>
        <button
          type="button"
          onClick={() => refreshOverview()}
          className="btn-tactile inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold hover:bg-red-700 cursor-pointer"
        >
          重新检测连接
        </button>
      </div>
    );
  }

  const activeIdx =
    overview.indices.find((i) => i.code === selectedIndexCode) || overview.indices[0];
  const totalBreadth = (overview.up_count ?? 0) + (overview.down_count ?? 0);
  const upRatioPct =
    totalBreadth > 0 && overview.up_count !== null ? (overview.up_count / totalBreadth) * 100 : 50;
  const brokenRateVal = overview.broken_rate ?? 0;

  return (
    <div className="space-y-4 sm:space-y-5">
      {/* Page Title */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-lg sm:text-xl font-extrabold tracking-tight text-slate-900">
            市场情绪与大盘风控总览
          </h1>
          <p className="text-xs text-slate-500 mt-1">
            主板（10cm）非 ST 打板监控 · 口径与 P0 总闸门严格一致 · 更新{" "}
            <span className="font-num font-medium text-slate-700">{overview.updated_at} UTC+8</span>
          </p>
        </div>
        <Link
          href="/watchlist"
          className="btn-tactile w-full sm:w-auto justify-center inline-flex items-center gap-1.5 text-xs font-bold px-3.5 py-2 rounded-xl bg-red-600 text-white hover:bg-red-700 shadow-xs"
        >
          <span>进入预案与盘中指令</span>
          <ArrowUpRight className="w-3.5 h-3.5" />
        </Link>
      </div>

      {/* 1. Top Indices (clickable to switch local Canvas chart) + Turnover Strip */}
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-3.5">
        {overview.indices.map((idx) => {
          const isUp = (idx.pct_change ?? 0) >= 0;
          const isSelected = activeIdx?.code === idx.code;
          return (
            <button
              key={idx.code}
              type="button"
              onClick={() => setSelectedIndexCode(idx.code)}
              className={`card-surface card-surface-hover p-3 sm:p-4 text-left flex flex-col justify-between cursor-pointer ${
                isSelected ? "ring-2 ring-slate-900/15 border-slate-400" : ""
              }`}
            >
              <div className="flex items-center justify-between gap-1 text-xs w-full">
                <span className="font-bold text-slate-700 truncate">{idx.name}</span>
                <span className="font-num text-[10px] sm:text-[11px] text-slate-400 shrink-0">
                  {idx.code}
                </span>
              </div>
              <div className="mt-2 flex flex-wrap items-baseline justify-between gap-1.5 w-full">
                <div
                  className={`font-num text-lg sm:text-2xl font-bold ${pctColorClass(idx.pct_change)}`}
                >
                  {fmtNumber(idx.price, 2)}
                </div>
                <span
                  className={`font-num text-[11px] sm:text-xs font-bold px-1.5 sm:px-2 py-0.5 rounded-md ${
                    isMissing(idx.pct_change)
                      ? "bg-slate-100 text-slate-400"
                      : isUp
                        ? "bg-red-50 text-red-700"
                        : "bg-emerald-50 text-emerald-700"
                  }`}
                >
                  {fmtSignedPct(idx.pct_change, 2)}
                </span>
              </div>
            </button>
          );
        })}

        <div className="card-surface p-3 sm:p-4 flex flex-col justify-between">
          <div className="flex items-center justify-between gap-1 text-xs">
            <span className="font-bold text-slate-700">两市成交额</span>
            <span className="text-[10px] sm:text-[11px] text-slate-400">沪深不含北交</span>
          </div>
          <div className="mt-2">
            <div
              className={`font-num text-lg sm:text-2xl font-bold ${
                isMissing(overview.turnover_trillion) ? "text-slate-400 text-sm" : "text-slate-900"
              }`}
            >
              {fmtNumber(overview.turnover_trillion, 2, " 万亿")}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              昨涨停今均溢价{" "}
              <span className={`font-num font-bold ${pctColorClass(overview.yesterday_lu_avg_pct)}`}>
                {fmtSignedPct(overview.yesterday_lu_avg_pct, 2)}
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* 2. Emotion Gauge + Market Breadth & Local Canvas K-line/Intraday Chart */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-5 card-surface p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-900">情绪温度仪表盘</h2>
            <span
              className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold border ${
                overview.risk.risk_p0_veto
                  ? "bg-red-50 text-red-700 border-red-200/80"
                  : "bg-emerald-50 text-emerald-700 border-emerald-200/80"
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

          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2.5">
              <div className="metric-well px-3.5 py-2.5">
                <div className="text-[11px] font-medium text-slate-500">总仓位上限</div>
                <div className="font-num text-lg font-bold text-slate-900 mt-0.5">
                  ≤ {overview.risk.total_pos_cap}%
                </div>
              </div>
              <div className="rounded-xl bg-red-50/75 border border-red-200/70 px-3.5 py-2.5">
                <div className="text-[11px] font-medium text-red-700">有效单票上限</div>
                <div className="font-num text-lg font-bold text-red-600 mt-0.5">
                  ≤ {overview.account.effective_single_cap}%
                </div>
              </div>
            </div>
            <p className="text-xs text-slate-600 leading-relaxed bg-slate-50/80 rounded-xl px-3 py-2 border border-slate-100">
              {overview.risk.strategy_advice}
            </p>
          </div>
        </div>

        <div className="lg:col-span-7 card-surface p-4 sm:p-5 flex flex-col justify-between gap-4">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 sm:gap-3">
            <div className="metric-well p-3">
              <div className="text-[11px] font-medium text-slate-500">涨停 / 跌停（非ST）</div>
              <div className="mt-1 font-num text-xl font-bold flex items-baseline gap-1.5">
                <span className={isMissing(overview.limit_up_count) ? "text-slate-400 text-xs" : "text-red-600"}>
                  {fmtInt(overview.limit_up_count)}
                </span>
                <span className="text-slate-300 text-sm">/</span>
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
              <div className="text-[11px] text-slate-400 mt-1">跌停 ≥ 12 触发核按钮防守</div>
            </div>

            <div className="metric-well p-3">
              <div className="text-[11px] font-medium text-slate-500">封板率 / 炸板率</div>
              <div className="mt-1 font-num text-xl font-bold flex items-baseline gap-1.5">
                <span className={isMissing(overview.seal_rate) ? "text-slate-400 text-xs" : "text-slate-900"}>
                  {fmtNumber(overview.seal_rate, 1, "%")}
                </span>
                <span className="text-slate-300 text-sm">/</span>
                <span
                  className={
                    isMissing(overview.broken_rate)
                      ? "text-slate-400 text-xs"
                      : brokenRateVal > 35
                        ? "text-red-600"
                        : "text-slate-600"
                  }
                >
                  {fmtNumber(overview.broken_rate, 1, "%")}
                </span>
              </div>
              <div className="relative mt-2 h-1.5 w-full rounded-full bg-slate-200 overflow-hidden">
                <div
                  className={`h-full transition-all duration-300 ${
                    brokenRateVal > 35 ? "bg-red-600" : "bg-amber-500"
                  }`}
                  style={{ width: `${isMissing(overview.broken_rate) ? 0 : Math.min(100, brokenRateVal)}%` }}
                />
                <div
                  className="absolute top-0 bottom-0 w-0.5 bg-slate-900/70"
                  style={{ left: "35%" }}
                  title="P0 炸板率阈值 35%"
                />
              </div>
            </div>

            <div className="metric-well p-3">
              <div className="text-[11px] font-medium text-slate-500">涨家数 / 跌家数</div>
              <div className="mt-1 font-num text-lg font-bold flex items-baseline gap-1">
                <span className={isMissing(overview.up_count) ? "text-slate-400 text-xs" : "text-red-600"}>
                  {fmtInt(overview.up_count)}
                </span>
                <span className="text-slate-300 text-sm">/</span>
                <span className={isMissing(overview.down_count) ? "text-slate-400 text-xs" : "text-emerald-600"}>
                  {fmtInt(overview.down_count)}
                </span>
              </div>
              <div className="mt-2.5 h-1.5 w-full rounded-full bg-emerald-500/80 overflow-hidden">
                <div
                  className="h-full bg-red-500 transition-all duration-300"
                  style={{ width: `${isMissing(overview.up_count) ? 0 : upRatioPct}%` }}
                />
              </div>
            </div>
          </div>

          <LocalKlineChart
            code={activeIdx?.code || "000001"}
            title={`${activeIdx?.name || "上证指数"}（本地Canvas渲染）`}
            isIndex={true}
            scenarioKey={overview.scenario}
            intradaySnapshot={activeIdx?.code === "000001" ? shanghaiChart : undefined}
            waitForIntradaySnapshot={activeIdx?.code === "000001" && overview.freshness_tag === "初始化中"}
            defaultPeriod="intraday"
            height={220}
          />
        </div>
      </section>

      {/* 3. Four-Grid Core Modules */}
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-3.5">
        <Link href="/watchlist" className="card-surface card-surface-hover p-3.5 sm:p-4 block group">
          <div className="flex items-center justify-between text-xs">
            <span className="font-bold text-slate-700 flex items-center gap-1.5">
              <Zap className="w-3.5 h-3.5 text-red-600 shrink-0" /> 09:25 竞价
            </span>
            <ArrowUpRight className="w-3.5 h-3.5 text-slate-400 group-hover:text-red-600 transition-colors" />
          </div>
          <div className="mt-2 font-num text-xl sm:text-2xl font-bold text-slate-900">
            {overview.auction_valid_count}{" "}
            <span className="text-xs font-normal text-slate-400">/ {overview.auction_total_count} 只</span>
          </div>
          <p className="mt-1 text-[11px] text-slate-500 line-clamp-1">剔除一字板与低开&lt;-3%</p>
        </Link>

        <div className="card-surface p-3.5 sm:p-4">
          <div className="flex items-center justify-between text-xs gap-1">
            <span className="font-bold text-slate-700 flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-amber-600 shrink-0" /> 连板高度
            </span>
            <span className="font-num text-[10px] sm:text-[11px] text-slate-500 shrink-0">
              2板+ {fmtInt(overview.streak_2plus_count, "家")}
            </span>
          </div>
          <div
            className={`mt-2 font-num text-xl sm:text-2xl font-bold ${
              isMissing(overview.max_streak) ? "text-slate-400 text-sm" : "text-red-600"
            }`}
          >
            {isMissing(overview.max_streak) ? MISSING_TEXT : `${overview.max_streak} 连板`}
          </div>
          <p className="mt-1 text-[11px] text-slate-500 line-clamp-1">聚焦主线首板与1进2</p>
        </div>

        <div className="card-surface p-3.5 sm:p-4">
          <div className="flex items-center justify-between text-xs gap-1">
            <span className="font-bold text-slate-700 flex items-center gap-1.5">
              <Flame className="w-3.5 h-3.5 text-red-600 shrink-0" /> 最强主线
            </span>
            <span className="text-[10px] text-slate-400 truncate hidden sm:inline">
              {overview.top_sector_source}
            </span>
          </div>
          <div
            className={`mt-2 text-lg sm:text-xl font-extrabold tracking-tight truncate ${
              isMissing(overview.top_sector) ? "text-slate-400 text-sm" : "text-slate-900"
            }`}
          >
            {overview.top_sector ?? MISSING_TEXT}
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            板块涨停{" "}
            <span className="font-num font-bold text-red-600">
              {fmtInt(overview.top_sector_count, " 家")}
            </span>
          </p>
        </div>

        <div className="card-surface p-3.5 sm:p-4">
          <div className="flex items-center justify-between text-xs gap-1">
            <span className="font-bold text-slate-700 flex items-center gap-1.5">
              <TrendingDown className="w-3.5 h-3.5 text-emerald-600 shrink-0" /> 亏钱大面
            </span>
            <span className="font-num text-[10px] sm:text-[11px] text-slate-500 shrink-0">
              跌停 {fmtInt(overview.limit_down_count, "家")}
            </span>
          </div>
          <div
            className={`mt-2 font-num text-xl sm:text-2xl font-bold ${
              isMissing(overview.big_loss_count)
                ? "text-slate-400 text-sm"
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

      {/* 4. Consecutive Ladder + Holdings & Trade Summary */}
      <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-7 card-surface p-4 sm:p-5">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-bold text-slate-900">连板天梯与板块梯队</h2>
            <span className="text-[11px] text-slate-400">{overview.top_sector_source}</span>
          </div>
          {overview.ladder.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-400">{MISSING_TEXT}</div>
          ) : (
            <div className="space-y-2">
              {overview.ladder.map((tier) => (
                <div
                  key={tier.streak}
                  className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 py-2.5 border-b border-slate-100 last:border-0"
                >
                  <span className="font-num w-14 shrink-0 text-center text-xs font-bold py-1 rounded-lg bg-red-50 text-red-700 border border-red-200/70">
                    {tier.streak} 连板
                  </span>
                  <div className="flex flex-wrap gap-1.5 sm:gap-2">
                    {tier.stocks.map((st) => (
                      <span
                        key={st.code}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-50 border border-slate-200/80 text-xs"
                      >
                        <span className="font-bold text-slate-900">{st.name}</span>
                        <span className="font-num text-[11px] text-slate-400">{st.code}</span>
                        <span className="text-[11px] font-medium text-red-600/85">{st.sector}</span>
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="lg:col-span-5 card-surface p-4 sm:p-5 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-3.5">
              <h2 className="text-sm font-bold text-slate-900">实盘账户绩效概览</h2>
              <Link href="/portfolio" className="text-xs font-semibold text-red-600 hover:underline">
                查看归因明细 →
              </Link>
            </div>

            <div className="grid grid-cols-2 gap-2.5 sm:gap-3">
              <div className="metric-well p-3">
                <div className="text-[11px] font-medium text-slate-500">已实现净盈亏</div>
                <div
                  className={`mt-1.5 font-num text-base sm:text-lg font-bold ${pctColorClass(
                    overview.trade_summary.total_net_pnl
                  )}`}
                >
                  {fmtCurrency(overview.trade_summary.total_net_pnl, true)}
                </div>
              </div>
              <div className="metric-well p-3">
                <div className="text-[11px] font-medium text-slate-500">实盘胜率</div>
                <div className="mt-1.5 font-num text-base sm:text-lg font-bold text-slate-900">
                  {fmtNumber(overview.trade_summary.win_rate, 1, "%")}
                </div>
              </div>
              <div className="metric-well p-3">
                <div className="text-[11px] font-medium text-slate-500">单笔均盈亏</div>
                <div
                  className={`mt-1.5 font-num text-sm sm:text-base font-bold ${pctColorClass(
                    overview.trade_summary.avg_pnl
                  )}`}
                >
                  {fmtCurrency(overview.trade_summary.avg_pnl, true)}
                </div>
              </div>
              <div className="metric-well p-3">
                <div className="text-[11px] font-medium text-slate-500">滚动 20 笔 EV</div>
                <div
                  className={`mt-1.5 font-num text-sm sm:text-base font-bold ${pctColorClass(
                    overview.trade_summary.latest_rolling_ev
                  )}`}
                >
                  {fmtSignedPct(overview.trade_summary.latest_rolling_ev, 2)}
                </div>
              </div>
            </div>
          </div>

          {overview.trade_summary.sample_warning && (
            <div className="mt-3.5 flex items-start gap-2 rounded-xl bg-amber-50 border border-amber-200/80 px-3 py-2.5 text-xs text-amber-900">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-600" />
              <span>{overview.trade_summary.sample_warning_text}</span>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
