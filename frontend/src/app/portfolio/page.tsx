"use client";

import React, { useState } from "react";
import Link from "next/link";
import { Heading, Refresh } from "@/components/Investing";
import {
  AlertTriangle,
  CheckCircle2,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
  X,
} from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "@/lib/api";
import { useResource, refresh } from "@/lib/resource";
import { fmtAlertTime } from "@/lib/format";
import { useMarket, useSession } from "@/components/MarketProvider";
import { ModalOverlay } from "@/components/ModalOverlay";
import { PositionExitSettings } from "@/components/PositionExitSettings";
import { fmtCurrency, fmtNumber, fmtSignedPct, pctColorClass } from "@/lib/format";
import type { OpenPosition, TradeAnalytics, TradeLogItem } from "@/lib/types";

export default function PortfolioPage() {
  const { refreshOverview } = useMarket();
  const { data: session } = useSession();
  const portfolio = useResource<Awaited<ReturnType<typeof api.getPositions>>>("/api/positions", 10000);
  const attribution = useResource<TradeAnalytics>("/api/trades/analytics");
  const history = useResource<{ items: TradeLogItem[] }>("/api/trades");
  const positions = portfolio.data?.items ?? [];
  const totalFloatPnl = portfolio.data?.total_float_pnl;
  const analytics = attribution.data;
  const trades = history.data?.items ?? [];
  const [closeError, setCloseError] = useState("");
  const [closingPos, setClosingPos] = useState<OpenPosition | null>(null);
  const [sellPrice, setSellPrice] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const loadAll = () => Promise.all(["/api/positions", "/api/trades/analytics", "/api/trades"]
    .map(key => refresh(key, true)));

  const handleClosePosition = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!closingPos) return;
    setSubmitting(true);
    setCloseError("");
    try {
      await api.closePosition(closingPos.id, Number(sellPrice), !closingPos.was_sealed_yesterday);
      setClosingPos(null);
      await loadAll();
      await refreshOverview();
    } catch {
      setCloseError("结算失败，请核对卖出价和账户权限。");
    } finally {
      setSubmitting(false);
    }
  };

  const exitBadge = (action: string) => {
    const waitingLabels: Record<string, string> = { WAIT_T1: "待 T+1", WAIT_WINDOW: "等待跟踪时段", WAIT_QUOTE: "等待当日行情" };
    const waiting = waitingLabels[action];
    if (waiting) {
      return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-bold text-slate-600">{waiting}</span>;
    }
    if (action === "STOP_LOSS_NOW") {
      return (
        <span className="px-2.5 py-0.5 rounded-full bg-red-600 text-white text-[11px] font-bold">
          P1 无条件止损
        </span>
      );
    }
    if (
      action === "TAKE_PROFIT_VWAP_BREAK" ||
      action === "EXIT_BELOW_ZERO" ||
      action === "EXIT_NO_STRENGTH"
    ) {
      return (
        <span className="px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-800 border border-amber-200 text-[11px] font-bold">
          P1 触发离场止盈
        </span>
      );
    }
    if (action === "LOCK_LIMIT_UP") {
      return (
        <span className="px-2.5 py-0.5 rounded-full bg-red-50 text-red-700 border border-red-200 text-[11px] font-bold">
          封板锁仓
        </span>
      );
    }
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 text-[11px] font-bold">
        守住均线观察
      </span>
    );
  };

  return (
    <div className="short-work portfolio-pane">
      <Heading title="持仓与归因" subtitle="次日 09:30–10:00 离场跟踪">
        <div className="tools">
          {session?.actions.includes("write") && <a href="#exit-tracking" className="text-btn">离场设置</a>}
          <Refresh run={loadAll} busy={portfolio.busy || history.busy || attribution.busy} />
        </div>
      </Heading>

      {session?.browser_workspace && <p className="footnote">这里仅记录持仓，不会下单。记录关联本浏览器，清除 Cookie 或换设备后无法找回。</p>}
      {(portfolio.error || attribution.error || history.error) && <div className="warning" role="alert">
        {portfolio.error || attribution.error || history.error}<button className="text-btn" onClick={loadAll}>重新获取</button>
      </div>}
      {/* Cooling-Off Alert Banner */}
      {analytics?.cooling_off_active && (
        <div className="flex items-start gap-2.5 rounded-2xl bg-amber-50 border border-amber-200 p-4 text-xs text-amber-900">
          <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5 text-amber-600" />
          <div>
            <div className="font-bold">
              冷静期熔断已激活：单票仓位上限强制减半（连续 2 笔盈利后自动解除）
            </div>
            <div className="mt-0.5 text-amber-800">触发原因：{analytics.cooling_off_reason}</div>
          </div>
        </div>
      )}

      {/* 1. Open Positions & Next-Day Exit Discipline */}
      <section className="card-surface p-5 space-y-3.5">
        <div className="row-between wrap">
          <h2>当前持仓</h2>
          <div className="text-xs text-slate-500">
            持仓浮盈
            <span className={`font-num font-bold ${pctColorClass(totalFloatPnl)}`}>
              {fmtCurrency(totalFloatPnl, true)}
            </span>
          </div>
        </div>

        {!portfolio.data ? <p>{portfolio.error ? "持仓读取失败" : "正在读取持仓…"}</p> : positions.length === 0 ? (
          <div className="empty-positions">
            <p>该账户暂无持仓记录</p>
            {session?.actions.includes("record") && <Link className="text-btn" href="/watchlist">查看短线预案</Link>}
          </div>
        ) : (
          <div className="space-y-3">
            {positions.map((pos) => (
              <div key={pos.id} className="metric-well p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-extrabold text-sm text-slate-900">{pos.stock_name}</span>
                    <span className="font-num text-xs text-slate-500">{pos.stock_code}</span>
                    <span
                      className={`px-2 py-0.5 rounded-md text-[11px] font-semibold ${
                        pos.was_sealed_yesterday
                          ? "bg-red-50 text-red-700"
                          : "bg-slate-900 text-white"
                      }`}
                    >
                      {pos.was_sealed_yesterday ? "昨日封板" : "昨日炸板未封"}
                    </span>
                    {!pos.is_disciplined && (
                      <span className="px-2 py-0.5 rounded-md bg-amber-100 text-amber-800 text-[11px] font-semibold">
                        违纪开仓
                      </span>
                    )}
                    {exitBadge(pos.exit_discipline.action)}
                    {pos.quote_time && <small>{pos.current_price == null ? "上次报价" : "报价"} {fmtAlertTime(pos.quote_time)}</small>}
                  </div>

                  <button
                    type="button"
                    disabled={!session?.actions.includes("record")}
                    onClick={() => {
                      setCloseError("");
                      setClosingPos(pos);
                      setSellPrice(pos.current_price?.toFixed(2) ?? "");
                    }}
                    className="btn-tactile px-3.5 py-1.5 rounded-xl bg-slate-900 text-white text-xs font-bold hover:bg-slate-800 cursor-pointer"
                  >
                    平仓结算
                  </button>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
                  <div>
                    <span className="text-slate-400 block text-[11px]">成本 / 现价</span>
                    <span className="font-num font-bold text-slate-900 mt-0.5 block">
                      {pos.buy_price.toFixed(2)} / {pos.current_price?.toFixed(2) ?? "—"}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block text-[11px]">开盘涨幅</span>
                    <span
                      className={`font-num font-bold mt-0.5 block ${pctColorClass(
                        pos.exit_discipline.open_pct
                      )}`}
                    >
                      {fmtSignedPct(pos.exit_discipline.open_pct)}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block text-[11px]">分时均价（VWAP）</span>
                    <span
                      className={`font-num font-bold mt-0.5 block ${
                        pos.exit_discipline.below_vwap ? "text-red-600" : "text-emerald-700"
                      }`}
                    >
                      {pos.vwap == null ? "—" : pos.vwap.toFixed(2) + (pos.exit_discipline.below_vwap ? "（跌破均线）" : "（均线上方）")}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block text-[11px]">持仓股数</span>
                    <span className="font-num font-bold text-slate-900 mt-0.5 block">
                      {pos.shares.toLocaleString()} 股
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block text-[11px]">实时浮盈</span>
                    <span
                      className={`font-num font-bold mt-0.5 block ${pctColorClass(pos.float_pnl)}`}
                    >
                      {fmtCurrency(pos.float_pnl, true)} ({fmtSignedPct(pos.float_pnl_pct)})
                    </span>
                  </div>
                </div>

                <div className="text-xs text-slate-700 bg-white border border-slate-200/80 rounded-xl px-3.5 py-2.5">
                  <strong className="text-slate-900">执行纪律：</strong>
                  {pos.exit_discipline.guidance}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {session?.actions.includes("write") && <PositionExitSettings onSaved={() => void loadAll()} />}

      {/* 2. Analytics & Rolling 20-Trade EV Curve + Violation Cost */}
      {analytics && analytics.total_trades > 0 && (
        <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-7 card-surface p-5 flex flex-col justify-between">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-3.5">
              <div>
                <h2 className="text-sm font-bold text-slate-900">滚动 20 笔数学期望（EV）曲线</h2>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  EV = 封板胜率 × 次日均盈 − 炸板败率 × 均亏 − 双边交易成本
                </p>
              </div>
              <div className="font-num text-sm font-bold">
                最新 EV
                <span className={pctColorClass(analytics.latest_rolling_ev)}>
                  {analytics.latest_rolling_ev == null ? "样本不足" : fmtSignedPct(analytics.latest_rolling_ev)}
                </span>
              </div>
            </div>

            {analytics.rolling_ev_curve.length > 0 && <div className="w-full h-56">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={analytics.rolling_ev_curve}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#E5E7EB" vertical={false} />
                  <XAxis dataKey="trade_index" tick={{ fontSize: 11, fill: "#64748B" }} />
                  <YAxis tick={{ fontSize: 11, fill: "#64748B" }} unit="%" />
                  <Tooltip
                    contentStyle={{
                      borderRadius: 12,
                      border: "1px solid #E5E7EB",
                      fontSize: 12,
                      boxShadow: "0 8px 20px -6px rgba(15,23,42,0.12)",
                    }}
                    formatter={(value) => [`${Number(value).toFixed(2)}%`, "滚动 EV"]}
                    labelFormatter={(idx) => `第 ${idx} 笔成交`}
                  />
                  <ReferenceLine y={0} stroke="#94A3B8" strokeDasharray="4 4" />
                  <Line
                    type="monotone"
                    dataKey="ev_pct"
                    stroke="#DC2626"
                    strokeWidth={2.5}
                    dot={{ r: 3.5, fill: "#FFFFFF", stroke: "#DC2626", strokeWidth: 2 }}
                    activeDot={{ r: 5 }}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>}

            {analytics.sample_warning && (
              <div className="mt-3 flex items-center gap-2 rounded-xl bg-amber-50 border border-amber-200/80 px-3 py-2 text-xs text-amber-900">
                <AlertTriangle className="w-4 h-4 shrink-0 text-amber-600" />
                <span>{analytics.sample_warning_text}</span>
              </div>
            )}
          </div>

          <div className="lg:col-span-5 card-surface p-5 space-y-4">
            <h2 className="text-sm font-bold text-slate-900">按交易纪律归因</h2>

            <div className="grid grid-cols-2 gap-3">
              <div className="rounded-xl bg-emerald-50/75 border border-emerald-200/80 p-3.5">
                <div className="flex items-center gap-1.5 text-xs font-bold text-emerald-800">
                  <CheckCircle2 className="w-3.5 h-3.5" /> 严守纪律交易
                </div>
                <div className="mt-2 font-num text-lg font-bold text-emerald-700">
                  {fmtCurrency(analytics.disciplined_stats.net_pnl, true)}
                </div>
                <div className="mt-1 text-[11px] text-emerald-700/85 font-num">
                  {analytics.disciplined_stats.count} 笔 · 胜率{" "}
                  {analytics.disciplined_stats.count ? fmtNumber(analytics.disciplined_stats.win_rate, 1, "%") : "—"}
                </div>
              </div>

              <div className="rounded-xl bg-red-50/80 border border-red-200/80 p-3.5">
                <div className="flex items-center gap-1.5 text-xs font-bold text-red-800">
                  <TrendingDown className="w-3.5 h-3.5" /> 违纪开仓代价
                </div>
                <div className="mt-2 font-num text-lg font-bold text-red-700">
                  {fmtCurrency(analytics.undisciplined_stats.net_pnl, true)}
                </div>
                <div className="mt-1 text-[11px] text-red-700/85 font-num">
                  {analytics.undisciplined_stats.count} 笔 · 胜率{" "}
                  {analytics.undisciplined_stats.count ? fmtNumber(analytics.undisciplined_stats.win_rate, 1, "%") : "—"}
                </div>
              </div>
            </div>

            <div className="pt-3 border-t border-slate-100 space-y-2.5 text-xs">
              <div className="flex justify-between">
                <span className="text-slate-500">综合实盘胜率 / 盈亏比</span>
                <span className="font-num font-bold text-slate-900">
                  {fmtNumber(analytics.win_rate, 1, "%")} / {analytics.profit_loss_ratio == null ? "—" : fmtNumber(analytics.profit_loss_ratio, 2)}
                </span>
              </div>
              <div className="space-y-1.5 pt-1">
                <div className="text-[11px] font-bold text-slate-500">按板位归因</div>
                {analytics.by_board_position.map((g) => (
                  <div key={g.label} className="flex items-center justify-between text-xs">
                    <span className="text-slate-700 font-medium">
                      {g.label}（{g.count} 笔）
                    </span>
                    <span className={`font-num font-bold ${pctColorClass(g.net_pnl)}`}>
                      胜率 {fmtNumber(g.win_rate, 0, "%")} · {fmtCurrency(g.net_pnl, true)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>
      )}

      {/* 3. Full Trade Logs (Responsive Mobile Cards + Desktop Table) */}
      <section className="card-surface overflow-hidden">
        <div className="px-4 sm:px-5 py-3.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <h2>已结算交易</h2>
          <span className="text-[11px] text-slate-400">已扣除双边佣金、过户费与卖出印花税</span>
        </div>

        {!trades.length ? <div className="empty-positions">
          <p>{history.error ? "流水暂不可用" : history.data ? "暂无已结算交易" : "正在读取交易…"}</p>
          <p className="footnote">结算后可查看胜率和交易纪律归因。积累 20 笔后显示滚动收益曲线。</p>
        </div> : <>
        {/* Mobile Cards */}
        <div className="md:hidden divide-y divide-slate-100">
          {trades.map((t) => (
            <div key={t.id} className="p-4 space-y-2 text-xs">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-bold text-slate-900">
                    {t.stock_name}{" "}
                    <span className="font-num font-normal text-slate-400">{t.stock_code}</span>
                  </div>
                  <div className="font-num text-[11px] text-slate-400 mt-0.5">
                    {t.trade_date} · {t.board_position} · {t.trigger_mode === "MODE_B_SEAL" ? "回封" : "扫板"}
                  </div>
                </div>
                <div className={`text-right font-num font-bold ${pctColorClass(t.net_pnl)}`}>
                  <div>{fmtCurrency(t.net_pnl, true)}</div>
                  <div className="text-[11px]">{fmtSignedPct(t.pnl_pct)}</div>
                </div>
              </div>
              <div className="flex items-center justify-between text-[11px] text-slate-500 font-num">
                <span>
                  {t.buy_price.toFixed(2)} → {t.sell_price.toFixed(2)} ({t.shares}股)
                </span>
                <span>税费 ¥{t.fee_total.toFixed(2)}</span>
              </div>
              <div className="text-[11px]">
                {t.is_disciplined ? (
                  <span className="inline-flex items-center gap-1 text-emerald-700 font-semibold">
                    <TrendingUp className="w-3 h-3" /> 严守纪律
                  </span>
                ) : (
                  <span className="text-red-600 font-semibold">
                    违纪：{t.violation_reason || "违纪"}
                  </span>
                )}
              </div>
            </div>
          ))}
        </div>

        {/* Desktop Table */}
        <div className="hidden md:block overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-slate-50/90 text-slate-500 border-b border-slate-200">
              <tr>
                <th className="px-5 py-2.5 font-semibold">日期 / 标的</th>
                <th className="px-3 py-2.5 font-semibold">板位 / 模式</th>
                <th className="px-3 py-2.5 font-semibold text-right">买 / 卖价</th>
                <th className="px-3 py-2.5 font-semibold text-right">综合税费</th>
                <th className="px-3 py-2.5 font-semibold text-right">净盈亏（%）</th>
                <th className="px-5 py-2.5 font-semibold">纪律审计</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {trades.map((t) => (
                <tr key={t.id} className="hover:bg-slate-50/70 transition-colors">
                  <td className="px-5 py-3">
                    <div className="font-bold text-slate-900">
                      {t.stock_name}{" "}
                      <span className="font-num font-normal text-slate-400">{t.stock_code}</span>
                    </div>
                    <div className="font-num text-[11px] text-slate-400">{t.trade_date}</div>
                  </td>
                  <td className="px-3 py-3">
                    <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 font-medium mr-1">
                      {t.board_position}
                    </span>
                    <span className="text-slate-500">
                      {t.trigger_mode === "MODE_B_SEAL" ? "回封" : "扫板"}
                    </span>
                  </td>
                  <td className="px-3 py-3 text-right font-num">
                    {t.buy_price.toFixed(2)} → {t.sell_price.toFixed(2)}
                    <div className="text-[10px] text-slate-400">{t.shares} 股</div>
                  </td>
                  <td className="px-3 py-3 text-right font-num text-slate-600">
                    ¥{t.fee_total.toFixed(2)}
                    <div className="text-[10px] text-slate-400">
                      佣{t.commission.toFixed(1)} 印{t.stamp_duty.toFixed(1)}
                    </div>
                  </td>
                  <td className={`px-3 py-3 text-right font-num font-bold ${pctColorClass(t.net_pnl)}`}>
                    {fmtCurrency(t.net_pnl, true)}
                    <div className="text-[11px]">{fmtSignedPct(t.pnl_pct)}</div>
                  </td>
                  <td className="px-5 py-3">
                    {t.is_disciplined ? (
                      <span className="inline-flex items-center gap-1 text-emerald-700 font-semibold">
                        <TrendingUp className="w-3.5 h-3.5" /> 守纪
                      </span>
                    ) : (
                      <span className="text-red-600 font-semibold">{t.violation_reason || "违纪"}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        </>}
      </section>

      {/* Close Position Modal */}
      {closingPos && (
        <ModalOverlay>
          <form
            onSubmit={handleClosePosition}
            className="card-surface rounded-b-none sm:rounded-2xl max-w-sm w-full max-h-[90dvh] overflow-y-auto overscroll-contain p-5 shadow-2xl space-y-4 animate-enter"
          >
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold text-slate-900">平仓结算 · {closingPos.stock_name}</h2>
              <button
                type="button"
                onClick={() => setClosingPos(null)}
                className="text-slate-400 hover:text-slate-600 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 mb-1.5">
                实际卖出成交价（元）
              </label>
              <input
                required
                type="number"
                step="0.01"
                value={sellPrice}
                onChange={(e) => setSellPrice(e.target.value)}
                className="w-full font-num rounded-xl border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <p className="text-[11px] text-slate-500">
              系统将自动扣除双边佣金（最低5元）、过户费与卖出印花税（0.05%）并写入实盘归因流水。
            </p>
            {closeError && <div className="warning" role="alert">{closeError}</div>}
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setClosingPos(null)}
                className="btn-tactile px-4 py-2 rounded-xl border border-slate-200 text-xs font-semibold text-slate-600 cursor-pointer"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="btn-tactile px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold hover:bg-red-700 cursor-pointer"
              >
                {submitting ? "结算中..." : "确认平仓"}
              </button>
            </div>
          </form>
        </ModalOverlay>
      )}
    </div>
  );
}
