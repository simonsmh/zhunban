"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  AlertOctagon,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ExternalLink,
  Plus,
  RefreshCw,
  Search,
  ShieldBan,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { api } from "@/lib/api";
import { useMarket } from "@/components/MarketProvider";
import { LocalKlineChart } from "@/components/LocalKlineChart";
import { OrderbookDepth } from "@/components/OrderbookDepth";
import { fmtNumber, fmtSignedPct, fmtTimeShort, pctColorClass } from "@/lib/format";
import type { WatchlistItem, WatchlistResponse } from "@/lib/types";

export default function WatchlistPage() {
  const { overview, refreshOverview } = useMarket();
  const [data, setData] = useState<WatchlistResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [showAddModal, setShowAddModal] = useState(false);
  const [orderTarget, setOrderTarget] = useState<WatchlistItem | null>(null);
  const [orderShares, setOrderShares] = useState("1000");
  const [orderError, setOrderError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [syncingAuction, setSyncingAuction] = useState(false);
  const [lookingUp, setLookingUp] = useState(false);
  const [expandedL5, setExpandedL5] = useState<Record<number, boolean>>({});
  const [feedback, setFeedback] = useState<string | null>(null);

  const [form, setForm] = useState({
    stock_code: "",
    stock_name: "",
    sector: "人形机器人",
    board_position: "首板",
    prev_close: "",
    float_cap_yi: "80",
    trigger_mode: "MODE_B_SEAL",
    reason_tag: "",
  });

  const load = useCallback(async () => {
    try {
      const res = await api.getWatchlist();
      setData(res);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [load, overview?.scenario]);

  const handleToggleMode = async (item: WatchlistItem, nextMode: "MODE_A_SWEEP" | "MODE_B_SEAL") => {
    if (item.trigger_mode === nextMode) return;
    await api.updateWatchlist(item.id, { trigger_mode: nextMode });
    await load();
  };

  const handleDelete = async (id: number) => {
    await api.deleteWatchlist(id);
    await load();
    await refreshOverview();
  };

  const handleSyncAuction = async () => {
    setSyncingAuction(true);
    try {
      const res = await api.syncWatchlistAuction();
      await load();
      await refreshOverview();
      setFeedback(`已完成 09:25 实盘竞价核对：共校验 ${res.checked} 只预案标的（已同步最新昨收、精确涨停价与量比）`);
      setTimeout(() => setFeedback(null), 6000);
    } finally {
      setSyncingAuction(false);
    }
  };

  const handleLookupQuote = async () => {
    const code = form.stock_code.trim();
    if (code.length < 6) {
      setOrderError("请输入完整 6 位股票代码再拉取实盘行情");
      return;
    }
    setLookingUp(true);
    setOrderError(null);
    try {
      const q = await api.lookupQuote(code);
      setForm((prev) => ({
        ...prev,
        stock_code: q.stock_code,
        stock_name: q.stock_name,
        prev_close: q.prev_close.toFixed(2),
        float_cap_yi: String(q.float_cap_yi || 50),
      }));
    } catch {
      setOrderError("未能从实盘行情源查询到该代码，请检查输入");
    } finally {
      setLookingUp(false);
    }
  };

  const handleAddSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setOrderError(null);
    try {
      await api.addWatchlist({
        stock_code: form.stock_code,
        stock_name: form.stock_name,
        sector: form.sector,
        board_position: form.board_position,
        prev_close: Number(form.prev_close),
        float_cap_yi: Number(form.float_cap_yi) || 50,
        trigger_mode: form.trigger_mode,
        reason_tag: form.reason_tag || undefined,
      });
      setShowAddModal(false);
      setForm({
        stock_code: "",
        stock_name: "",
        sector: "人形机器人",
        board_position: "首板",
        prev_close: "",
        float_cap_yi: "80",
        trigger_mode: "MODE_B_SEAL",
        reason_tag: "",
      });
      await load();
      await refreshOverview();
    } catch (err: unknown) {
      const e2 = err as { detail?: string };
      setOrderError(typeof e2.detail === "string" ? e2.detail : "添加预案失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirmOrder = async (forceOverride = false) => {
    if (!orderTarget) return;
    setSubmitting(true);
    setOrderError(null);
    try {
      const shares = Math.max(100, Math.floor(Number(orderShares) / 100) * 100);
      await api.openPosition({
        stock_code: orderTarget.stock_code,
        stock_name: orderTarget.stock_name,
        buy_price: orderTarget.live.current_price,
        shares,
        prev_close: orderTarget.prev_close,
        was_sealed_yesterday: true,
        board_position: orderTarget.board_position,
        trigger_mode: orderTarget.trigger_mode,
        force_override: forceOverride,
      });
      setOrderTarget(null);
      setFeedback(
        `已记录持仓：${orderTarget.stock_name}（${shares} 股 @ ¥${orderTarget.live.current_price.toFixed(2)}）`
      );
      setTimeout(() => setFeedback(null), 5000);
      await refreshOverview();
    } catch (err: unknown) {
      const e2 = err as { detail?: { message?: string } | string };
      const msg =
        typeof e2.detail === "object" && e2.detail?.message
          ? e2.detail.message
          : typeof e2.detail === "string"
            ? e2.detail
            : "风控拦截：超出允许仓位上限";
      setOrderError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const previewLimitUp = form.prev_close
    ? (Math.round(Number(form.prev_close) * 1.1 * 100) / 100).toFixed(2)
    : "—";

  const capital = overview?.account.capital ?? 200000;
  const estOrderValue = orderTarget ? orderTarget.live.current_price * (Number(orderShares) || 0) : 0;
  const estOrderPct = capital > 0 ? (estOrderValue / capital) * 100 : 0;
  const allowedCap = data?.effective_single_cap ?? 0;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-extrabold tracking-tight text-slate-900">
            09:25 预案池与盘中打板指令
          </h1>
          <p className="text-xs text-slate-500 mt-1">
            精准涨停价{" "}
            <code className="font-num bg-white border border-slate-200 px-1.5 py-0.5 rounded-md text-slate-700">
              round(昨收 × 1.10, 2)
            </code>{" "}
            驱动 · 每日精选 ≤ 5 只 · 当前有效单票仓位上限{" "}
            <span className="font-num font-bold text-red-600">≤ {allowedCap}%</span>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto">
          <button
            id="btn-sync-auction"
            type="button"
            disabled={syncingAuction}
            onClick={handleSyncAuction}
            className="btn-tactile flex-1 sm:flex-none justify-center inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-white border border-slate-200 text-slate-700 text-xs font-bold hover:bg-slate-50 cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncingAuction ? "animate-spin" : ""}`} />
            <span>{syncingAuction ? "核对中..." : "09:25 竞价核对"}</span>
          </button>
          <button
            id="btn-add-watchlist"
            type="button"
            onClick={() => {
              setOrderError(null);
              setShowAddModal(true);
            }}
            className="btn-tactile flex-1 sm:flex-none justify-center inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-slate-900 text-white text-xs font-bold hover:bg-slate-800 cursor-pointer shadow-xs"
          >
            <Plus className="w-4 h-4" /> 添加预案标的
          </button>
        </div>
      </div>

      {feedback && (
        <div className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-emerald-50 border border-emerald-200 text-xs font-semibold text-emerald-800 animate-enter">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{feedback}</span>
        </div>
      )}

      {loading || !data ? (
        <div className="space-y-3 animate-pulse">
          {[1, 2, 3].map((i) => (
            <div key={i} className="h-36 rounded-2xl bg-white border border-slate-200" />
          ))}
        </div>
      ) : (
        <div className="space-y-4">
          {data.items.map((item) => {
            const st = item.live.status;
            const isP0Blocked = data.risk.risk_p0_veto || st === "P0_BLOCKED";
            const isReverseVeto = st === "REVERSE_VETO";
            const isExcluded =
              item.auction_status === "EXCLUDED_ONE_WORD" || item.auction_status === "EXCLUDED_LOW_OPEN";
            const canTrigger = !isP0Blocked && !isReverseVeto && !isExcluded;
            const progressToLimit = Math.min(
              100,
              Math.max(0, ((item.live.pct_change + 10) / (item.exact_limit_up_pct + 10)) * 100)
            );

            return (
              <article
                key={item.id}
                className={`card-surface p-4 sm:p-5 transition-all ${
                  isExcluded ? "opacity-65 bg-slate-50/70" : "card-surface-hover"
                }`}
              >
                <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3.5 sm:gap-4">
                  {/* Left: Stock identity & Exact Limit-Up Price */}
                  <div className="space-y-2 flex-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                      <span className="text-base font-extrabold text-slate-900 tracking-tight">
                        {item.stock_name}
                      </span>
                      <span className="font-num text-xs font-medium text-slate-500">{item.stock_code}</span>
                      <span className="px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 text-[11px] font-semibold">
                        {item.sector}
                      </span>
                      <span className="px-2 py-0.5 rounded-md bg-red-50 text-red-700 text-[11px] font-bold">
                        {item.board_position}
                      </span>

                      {st === "P2_TRIGGER" && !isP0Blocked && (
                        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-red-600 text-white text-[11px] font-bold shadow-xs">
                          <Zap className="w-3 h-3" /> P2 出手确认
                        </span>
                      )}
                      {st === "P3_PREPARE" && !isP0Blocked && (
                        <span className="px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-800 border border-amber-200 text-[11px] font-bold">
                          P3 准备预警
                        </span>
                      )}
                      {isP0Blocked && (
                        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-red-100 text-red-800 border border-red-200 text-[11px] font-bold">
                          <AlertOctagon className="w-3 h-3" /> P0 大盘否决屏蔽
                        </span>
                      )}
                      {isReverseVeto && (
                        <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-slate-900 text-white text-[11px] font-bold">
                          <ShieldBan className="w-3 h-3" /> 个股反向否决
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1 text-xs text-slate-600">
                      <span>
                        昨收 <strong className="font-num text-slate-900">{item.prev_close.toFixed(2)}</strong>
                      </span>
                      <span>
                        精确涨停价{" "}
                        <strong className="font-num text-red-600">{item.limit_up_price.toFixed(2)}</strong>
                        <span className="font-num text-[11px] text-slate-400 ml-1">
                          (+{item.exact_limit_up_pct.toFixed(2)}%)
                        </span>
                      </span>
                      <span>
                        09:25 竞价{" "}
                        <strong className={`font-num ${pctColorClass(item.auction_pct)}`}>
                          {fmtSignedPct(item.auction_pct)}
                        </strong>
                      </span>
                    </div>

                    {item.reason_tag && (
                      <div className="text-xs text-slate-500">
                        催化逻辑：{item.reason_tag}（{item.reason_source || "东方财富概念"}）
                      </div>
                    )}

                    {/* Limit-up proximity bar */}
                    <div className="pt-0.5 max-w-md">
                      <div className="flex justify-between text-[10px] text-slate-400 mb-1">
                        <span>冲击涨停进度</span>
                        <span className="font-num">距涨停 {item.live.dist_to_lu_pct.toFixed(2)}%</span>
                      </div>
                      <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                        <div
                          className={`h-full rounded-full transition-all duration-300 ${
                            item.live.dist_to_lu_pct <= 0.05 ? "bg-red-600" : "bg-amber-500"
                          }`}
                          style={{ width: `${progressToLimit}%` }}
                        />
                      </div>
                    </div>
                  </div>

                  {/* Right: Live Price + Segmented Mode Toggle + Action Button */}
                  <div className="flex items-center justify-between sm:justify-end gap-4 shrink-0 pt-2 sm:pt-0 border-t sm:border-t-0 border-slate-100">
                    <div className="text-left sm:text-right">
                      <div className={`font-num text-2xl font-bold ${pctColorClass(item.live.pct_change)}`}>
                        {item.live.current_price.toFixed(2)}
                      </div>
                      <div className={`font-num text-xs font-bold ${pctColorClass(item.live.pct_change)}`}>
                        {fmtSignedPct(item.live.pct_change)}
                      </div>
                    </div>

                    <div className="flex flex-col items-end gap-2">
                      <button
                        type="button"
                        disabled={!canTrigger}
                        onClick={() => {
                          setOrderError(null);
                          setOrderTarget(item);
                        }}
                        className={`btn-tactile px-4 py-2 rounded-xl text-xs font-bold transition-colors ${
                          canTrigger
                            ? st === "P2_TRIGGER"
                              ? "bg-red-600 text-white hover:bg-red-700 cursor-pointer shadow-sm"
                              : "bg-slate-900 text-white hover:bg-slate-800 cursor-pointer"
                            : "bg-slate-100 text-slate-400 border border-slate-200 cursor-not-allowed"
                        }`}
                      >
                        {isP0Blocked ? "P0 已锁定" : isReverseVeto ? "已否决" : "确认出手"}
                      </button>

                      <div className="flex items-center gap-1.5">
                        <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200/80 text-[11px]">
                          <button
                            type="button"
                            onClick={() => handleToggleMode(item, "MODE_A_SWEEP")}
                            className={`px-2 py-0.5 rounded-md font-semibold cursor-pointer transition-colors ${
                              item.trigger_mode === "MODE_A_SWEEP"
                                ? "bg-white text-slate-900 shadow-xs"
                                : "text-slate-500 hover:text-slate-700"
                            }`}
                          >
                            A扫板
                          </button>
                          <button
                            type="button"
                            onClick={() => handleToggleMode(item, "MODE_B_SEAL")}
                            className={`px-2 py-0.5 rounded-md font-semibold cursor-pointer transition-colors ${
                              item.trigger_mode === "MODE_B_SEAL"
                                ? "bg-white text-slate-900 shadow-xs"
                                : "text-slate-500 hover:text-slate-700"
                            }`}
                          >
                            B回封
                          </button>
                        </div>
                        <button
                          type="button"
                          onClick={() => handleDelete(item.id)}
                          className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50 transition-colors cursor-pointer"
                          title="移出预案池"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Orderbook & Rule Metrics Strip */}
                <div className="mt-3.5 pt-3 border-t border-slate-100 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 sm:gap-2.5 text-xs">
                  <div className="metric-well px-3 py-2">
                    <div className="text-[10px] font-medium text-slate-400">封单金额 / 时长</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {item.live.seal_amount_wan > 0
                        ? `${Math.round(item.live.seal_amount_wan).toLocaleString()}万 · ${item.live.sealed_seconds}s`
                        : "未封板"}
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="text-[10px] font-medium text-slate-400">卖一余量 / 3s衰减</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {Math.round(item.live.ask1_amount_wan)}万 · {item.live.ask1_decay_3s_pct.toFixed(0)}%
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="text-[10px] font-medium text-slate-400">卖一至卖五总额</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {Math.round(item.live.ask1_to_5_total_wan).toLocaleString()}万
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="text-[10px] font-medium text-slate-400">分时均线乖离</div>
                    <div className="font-num font-bold text-slate-900 mt-0.5">
                      {fmtSignedPct(item.live.vwap_bias_pct)}
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="text-[10px] font-medium text-slate-400">换手率（&gt;35%否决）</div>
                    <div
                      className={`font-num font-bold mt-0.5 ${
                        item.live.turnover_pct > 35 ? "text-red-600" : "text-slate-900"
                      }`}
                    >
                      {fmtNumber(item.live.turnover_pct, 1, "%")}
                    </div>
                  </div>
                  <div className="metric-well px-3 py-2">
                    <div className="text-[10px] font-medium text-slate-400">炸板次数（&gt;2次否决）</div>
                    <div
                      className={`font-num font-bold mt-0.5 ${
                        item.live.broken_count > 2 ? "text-red-600" : "text-slate-900"
                      }`}
                    >
                      {item.live.broken_count} 次
                    </div>
                  </div>
                </div>

                {/* Expandable Local Canvas K-line / Intraday + 5-Level Orderbook Depth */}
                <div className="mt-3">
                  <button
                    type="button"
                    onClick={() =>
                      setExpandedL5((prev) => ({ ...prev, [item.id]: !prev[item.id] }))
                    }
                    className="inline-flex items-center gap-1 text-[11px] font-semibold text-slate-500 hover:text-slate-900 cursor-pointer"
                  >
                    <ChevronDown
                      className={`w-3.5 h-3.5 transition-transform ${
                        expandedL5[item.id] ? "rotate-180" : ""
                      }`}
                    />
                    <span>
                      {expandedL5[item.id] ? "收起分时/日K与五档盘口" : "展开分时/日K走势与五档盘口"}
                      {item.live.orderbook_source ? `（${item.live.orderbook_source}）` : ""}
                    </span>
                  </button>
                  {expandedL5[item.id] && (
                    <div className="mt-3 pt-3 border-t border-slate-100 grid grid-cols-1 xl:grid-cols-12 gap-4">
                      <div className="xl:col-span-7">
                        <LocalKlineChart
                          code={item.stock_code}
                          title={`${item.stock_name}（${item.stock_code}）`}
                          isIndex={false}
                          scenarioKey={overview?.scenario || ""}
                          defaultPeriod="intraday"
                          height={210}
                          limitUpPrice={item.limit_up_price}
                        />
                      </div>
                      <div className="xl:col-span-5">
                        <OrderbookDepth
                          bids={item.live.bids}
                          asks={item.live.asks}
                          source={item.live.orderbook_source}
                          quoteTime={item.live.quote_time}
                        />
                      </div>
                    </div>
                  )}
                </div>

                {/* Warnings: Auction Note / Reverse Veto / Announcement Risks */}
                {(item.auction_note || item.live.reverse_veto_reason || item.risk_announcements.length > 0) && (
                  <div className="mt-3 space-y-1.5">
                    {item.live.reverse_veto_reason && (
                      <div className="flex items-center gap-2 text-xs text-red-800 bg-red-50/90 border border-red-200/80 rounded-xl px-3 py-2 font-medium">
                        <ShieldBan className="w-3.5 h-3.5 shrink-0 text-red-600" />
                        <span>反向一票否决：{item.live.reverse_veto_reason}</span>
                      </div>
                    )}
                    {item.auction_status !== "VALID" && item.auction_note && (
                      <div className="flex items-center gap-2 text-xs text-amber-900 bg-amber-50/90 border border-amber-200/80 rounded-xl px-3 py-2">
                        <AlertTriangle className="w-3.5 h-3.5 shrink-0 text-amber-600" />
                        <span>09:25 竞价核对：{item.auction_note}</span>
                      </div>
                    )}
                    {item.risk_announcements.map((ann) => (
                      <div
                        key={ann.id}
                        className="flex flex-wrap items-center justify-between gap-2 text-xs text-red-900 bg-red-50/75 border border-red-200/75 rounded-xl px-3 py-2"
                      >
                        <div className="flex items-center gap-2">
                          <span className="px-1.5 py-0.5 rounded bg-red-600 text-white text-[10px] font-bold">
                            公告排雷
                          </span>
                          <span className="font-semibold">{ann.title}</span>
                        </div>
                        <a
                          href={ann.origin_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-[11px] font-semibold text-red-700 hover:underline shrink-0"
                        >
                          来源：{ann.source_name} · {fmtTimeShort(ann.published_at)}
                          <ExternalLink className="w-3 h-3" />
                        </a>
                      </div>
                    ))}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}

      {/* Order Confirmation Modal (Mobile bottom-sheet + Desktop centered) */}
      {orderTarget && (
        <div className="fixed inset-0 z-50 bg-slate-900/45 backdrop-blur-sm flex items-end sm:items-center justify-center p-0 sm:p-4">
          <div className="card-surface rounded-b-none sm:rounded-2xl max-w-md w-full max-h-[90dvh] overflow-y-auto p-5 shadow-2xl space-y-4 animate-enter">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold text-slate-900">
                下单前风控与仓位二次确认 · {orderTarget.stock_name}
              </h2>
              <button
                type="button"
                onClick={() => setOrderTarget(null)}
                className="text-slate-400 hover:text-slate-600 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="metric-well p-3.5 text-xs space-y-2">
              <div className="flex justify-between">
                <span className="text-slate-500">精确涨停价 / 当前价</span>
                <span className="font-num font-bold text-red-600">
                  ¥{orderTarget.limit_up_price.toFixed(2)} / ¥{orderTarget.live.current_price.toFixed(2)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">当前允许单票仓位上限</span>
                <span className="font-num font-bold text-slate-900">≤ {allowedCap}%</span>
              </div>
              <div className="flex justify-between">
                <span className="text-slate-500">本次拟下单仓位占比</span>
                <span
                  className={`font-num font-bold ${
                    estOrderPct > allowedCap ? "text-red-600" : "text-emerald-600"
                  }`}
                >
                  {estOrderPct.toFixed(1)}%（¥{estOrderValue.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}）
                </span>
              </div>
            </div>

            <div>
              <label htmlFor="input-order-shares" className="block text-xs font-semibold text-slate-700 mb-1.5">
                买入股数（100 股整数倍）
              </label>
              <input
                id="input-order-shares"
                type="number"
                step={100}
                min={100}
                value={orderShares}
                onChange={(e) => setOrderShares(e.target.value)}
                className="w-full font-num rounded-xl border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-red-500/20 focus:border-red-500"
              />
            </div>

            {estOrderPct > allowedCap && (
              <div className="rounded-xl bg-red-50 border border-red-200 p-3 text-xs text-red-700 font-medium">
                风控提示：本次拟买入仓位 {estOrderPct.toFixed(1)}% 超出允许上限 {allowedCap}%，系统将默认拦截。
              </div>
            )}

            {orderError && (
              <div className="rounded-xl bg-red-50 border border-red-200 p-3 text-xs text-red-700 font-medium">
                {orderError}
              </div>
            )}

            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setOrderTarget(null)}
                className="btn-tactile px-4 py-2 rounded-xl border border-slate-200 text-xs font-semibold text-slate-600 hover:bg-slate-50 cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                disabled={submitting}
                onClick={() => handleConfirmOrder(false)}
                className="btn-tactile px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold hover:bg-red-700 cursor-pointer disabled:opacity-50"
              >
                {submitting ? "校验中..." : "按纪律确认录入持仓"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Add Watchlist Modal with Live Quote Auto-Fill */}
      {showAddModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/45 backdrop-blur-sm flex items-end sm:items-center justify-center p-0 sm:p-4">
          <form
            onSubmit={handleAddSubmit}
            className="card-surface rounded-b-none sm:rounded-2xl max-w-md w-full max-h-[90dvh] overflow-y-auto p-5 shadow-2xl space-y-3.5 animate-enter"
          >
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold text-slate-900">添加盘前精选预案（上限 5 只）</h2>
              <button
                type="button"
                onClick={() => setShowAddModal(false)}
                className="text-slate-400 hover:text-slate-600 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div className="col-span-2">
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  股票代码（支持一键拉取腾讯/新浪实盘昨收与流通市值）
                </label>
                <div className="flex gap-2">
                  <input
                    required
                    placeholder="如 000603"
                    value={form.stock_code}
                    onChange={(e) => setForm({ ...form, stock_code: e.target.value })}
                    className="flex-1 font-num rounded-xl border border-slate-300 px-3 py-1.5 text-sm"
                  />
                  <button
                    type="button"
                    disabled={lookingUp}
                    onClick={handleLookupQuote}
                    className="btn-tactile inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-slate-100 border border-slate-200 text-slate-800 text-xs font-bold hover:bg-slate-200 cursor-pointer shrink-0 disabled:opacity-50"
                  >
                    <Search className="w-3.5 h-3.5" />
                    <span>{lookingUp ? "拉取中..." : "拉取实盘"}</span>
                  </button>
                </div>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">股票名称</label>
                <input
                  required
                  placeholder="如 盛达资源"
                  value={form.stock_name}
                  onChange={(e) => setForm({ ...form, stock_name: e.target.value })}
                  className="w-full rounded-xl border border-slate-300 px-3 py-1.5 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">流通市值（亿元）</label>
                <input
                  type="number"
                  step="0.1"
                  value={form.float_cap_yi}
                  onChange={(e) => setForm({ ...form, float_cap_yi: e.target.value })}
                  className="w-full font-num rounded-xl border border-slate-300 px-3 py-1.5 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">昨日收盘价</label>
                <input
                  required
                  type="number"
                  step="0.01"
                  placeholder="14.32"
                  value={form.prev_close}
                  onChange={(e) => setForm({ ...form, prev_close: e.target.value })}
                  className="w-full font-num rounded-xl border border-slate-300 px-3 py-1.5 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">预计算精准涨停价</label>
                <div className="font-num rounded-xl bg-red-50 border border-red-200 px-3 py-1.5 text-sm font-bold text-red-600">
                  ¥{previewLimitUp}
                </div>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">主线板块</label>
                <input
                  value={form.sector}
                  onChange={(e) => setForm({ ...form, sector: e.target.value })}
                  className="w-full rounded-xl border border-slate-300 px-3 py-1.5 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">板位</label>
                <select
                  value={form.board_position}
                  onChange={(e) => setForm({ ...form, board_position: e.target.value })}
                  className="w-full rounded-xl border border-slate-300 px-3 py-1.5 text-sm bg-white"
                >
                  <option value="首板">首板</option>
                  <option value="1进2">1进2</option>
                  <option value="连板">连板</option>
                </select>
              </div>
            </div>

            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">触发模式</label>
              <select
                value={form.trigger_mode}
                onChange={(e) => setForm({ ...form, trigger_mode: e.target.value })}
                className="w-full rounded-xl border border-slate-300 px-3 py-1.5 text-sm bg-white"
              >
                <option value="MODE_B_SEAL">模式 B：确认封板 / 分歧回封（推荐默认）</option>
                <option value="MODE_A_SWEEP">模式 A：扫板模式（高弹性）</option>
              </select>
            </div>

            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1">涨停/入选逻辑</label>
              <input
                placeholder="主线共振+换手充分"
                value={form.reason_tag}
                onChange={(e) => setForm({ ...form, reason_tag: e.target.value })}
                className="w-full rounded-xl border border-slate-300 px-3 py-1.5 text-sm"
              />
            </div>

            {orderError && (
              <div className="rounded-xl bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700">
                {orderError}
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setShowAddModal(false)}
                className="btn-tactile px-4 py-2 rounded-xl border border-slate-200 text-xs font-semibold text-slate-600 cursor-pointer"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="btn-tactile px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold hover:bg-red-700 cursor-pointer"
              >
                保存预案
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
