"use client";

import React, { useLayoutEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  AlertOctagon,
  Bell,
  Briefcase,
  ChartNoAxesCombined,
  ChevronRight,
  Crosshair,
  Newspaper,
  Radio,
  RefreshCw,
  ShieldAlert,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { useMarket } from "./MarketProvider";

const NAV_ITEMS = [
  { href: "/", label: "情绪总览", shortLabel: "总览", icon: Activity },
  { href: "/watchlist", label: "预案与指令", shortLabel: "打板", icon: Crosshair },
  { href: "/portfolio", label: "持仓与归因", shortLabel: "持仓", icon: Briefcase },
  { href: "/backtest", label: "回测策略", shortLabel: "回测", icon: ChartNoAxesCombined },
  { href: "/news", label: "公告排雷", shortLabel: "排雷", icon: Newspaper },
  { href: "/alerts", label: "告警订阅", shortLabel: "告警", icon: Bell },
];

const SCENARIOS = [
  { id: "launch_window", label: "启动发酵（允许）" },
  { id: "climax_p0_veto", label: "高潮分歧（P0熔断）" },
  { id: "ebb_nuclear", label: "退潮核按钮（P0）" },
  { id: "data_missing", label: "缺数演练（—）" },
  { id: "live_feed", label: "实盘五档盘口（东财/腾讯/新浪）" },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { overview, wsConnected, switchScenario, refreshOverview, toasts, dismissToast } = useMarket();
  const [switching, setSwitching] = useState(false);
  const shellRef = useRef<HTMLDivElement>(null);
  const headerStackRef = useRef<HTMLDivElement>(null);

  const risk = overview?.risk;
  const isP0Veto = risk?.risk_p0_veto === true;
  const isDataAnomaly = risk?.risk_data_anomaly === true;

  useLayoutEffect(() => {
    const shell = shellRef.current;
    const headerStack = headerStackRef.current;
    if (!shell || !headerStack) return;

    const measureHeader = () => {
      const height = headerStack.getBoundingClientRect().height;
      shell.style.setProperty("--app-header-height", `${height}px`);
    };
    measureHeader();
    const observer = new ResizeObserver(measureHeader);
    observer.observe(headerStack);
    return () => observer.disconnect();
  }, []);

  const handleScenarioChange = async (next: string) => {
    setSwitching(true);
    try {
      await switchScenario(next);
    } finally {
      setSwitching(false);
    }
  };

  const usedPct = overview?.account.used_position_pct ?? 0;
  const totalCap = overview?.risk.total_pos_cap ?? 0;

  return (
    <div ref={shellRef} className="min-h-screen flex flex-col text-slate-900 pb-[calc(5rem+env(safe-area-inset-bottom))] md:pb-0">
      <div ref={headerStackRef} className="sticky top-0 z-40">
        {isP0Veto && (
          <div
            id="p0-global-veto-banner"
            role="alert"
            className={`w-full px-3 sm:px-4 py-2 text-white border-b ${
              isDataAnomaly
                ? "bg-amber-700 border-amber-800/40"
                : "bg-red-600 border-red-700/40"
            }`}
          >
            <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-1.5 text-[11px] sm:text-xs font-medium">
              <div className="flex items-center gap-2">
                {isDataAnomaly ? (
                  <ShieldAlert className="w-4 h-4 shrink-0" />
                ) : (
                  <AlertOctagon className="w-4 h-4 shrink-0" />
                )}
                <span className="font-bold tracking-wide">
                  {isDataAnomaly
                    ? "【风控数据异常】核心指标获取失败，已暂停自动出手建议"
                    : "【P0 熔断 · 全局否决生效】已锁定全部「出手」指令，仅允许持仓止损/平仓"}
                </span>
              </div>
              <div className="text-red-100 text-[11px] font-num">
                {risk?.veto_reasons?.join(" ｜ ")}
              </div>
            </div>
          </div>
        )}

        <header className="bg-white/92 backdrop-blur-md border-b border-slate-200/80">
          <div className="max-w-7xl mx-auto px-3 sm:px-6 h-14 flex items-center justify-between gap-2 sm:gap-3">
            <div className="flex items-center gap-2.5 sm:gap-3.5 min-w-0">
              <Link href="/" className="flex items-center gap-2 sm:gap-2.5 shrink-0 group">
                <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-red-600 to-red-700 flex items-center justify-center text-white font-bold text-sm tracking-tight shadow-sm ring-1 ring-red-700/20 group-hover:scale-[1.03] transition-transform">
                  板
                </div>
                <div className="leading-tight">
                  <div className="text-sm font-extrabold tracking-tight text-slate-900">短线台</div>
                  <div className="text-[10px] font-medium tracking-wider text-slate-400 uppercase hidden sm:block">
                    A-Share 10cm Execution
                  </div>
                </div>
              </Link>

              {overview && (
                <div className="hidden lg:flex items-center gap-2 pl-3.5 border-l border-slate-200 text-xs">
                  <span className="font-num font-medium text-slate-600">{overview.trade_date}</span>
                  <span
                    className={`px-2 py-0.5 rounded-md text-[11px] font-semibold ${
                      overview.freshness_tag === "盘中实时"
                        ? "bg-red-50 text-red-700 border border-red-200/80"
                        : "bg-slate-100 text-slate-600 border border-slate-200"
                    }`}
                  >
                    {overview.freshness_tag}
                  </span>
                  <span className="text-slate-500 flex items-center gap-1 text-[11px]">
                    <Radio className="w-3 h-3 text-slate-400" />
                    {overview.data_source_label}
                  </span>
                  {overview.is_snapshot_delayed && (
                    <span
                      className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 border border-amber-200/80 text-[10px] font-medium"
                      title="非逐笔 Level-2，存在普通快照刷新延迟"
                    >
                      快照延迟提示
                    </span>
                  )}
                </div>
              )}
            </div>

            <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
              <label htmlFor="scenario-select" className="sr-only">
                盘面场景切换
              </label>
              <select
                id="scenario-select"
                value={overview?.scenario || "live_feed"}
                disabled={switching}
                onChange={(e) => handleScenarioChange(e.target.value)}
                className="max-w-[144px] sm:max-w-none truncate text-[11px] sm:text-xs bg-slate-50 hover:bg-slate-100 border border-slate-200/90 rounded-xl px-2 sm:px-2.5 py-1.5 text-slate-700 font-semibold focus:outline-none focus:ring-2 focus:ring-red-500/20 focus:border-red-500 cursor-pointer transition-colors"
              >
                {SCENARIOS.map((sc) => (
                  <option key={sc.id} value={sc.id}>
                    {sc.label}
                  </option>
                ))}
              </select>

              <button
                id="btn-refresh-market"
                type="button"
                onClick={() => refreshOverview()}
                className="btn-tactile p-1.5 rounded-xl border border-slate-200/90 bg-white text-slate-600 hover:bg-slate-50 hover:text-slate-900 cursor-pointer"
                title="手动刷新快照"
              >
                <RefreshCw className={`w-4 h-4 ${switching ? "animate-spin" : ""}`} />
              </button>

              <div
                className={`hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-xl text-[11px] font-semibold border ${
                  wsConnected
                    ? "bg-emerald-50/90 text-emerald-700 border-emerald-200/80"
                    : "bg-slate-100 text-slate-500 border-slate-200"
                }`}
                title={wsConnected ? "WebSocket 长连接实时推送中" : "轮询降级模式"}
              >
                {wsConnected ? <Wifi className="w-3.5 h-3.5" /> : <WifiOff className="w-3.5 h-3.5" />}
                <span>{wsConnected ? "实时通道" : "重连中"}</span>
              </div>
            </div>
          </div>

          {/* Mobile & Tablet Status Sub-Strip (visible below lg) */}
          {overview && (
            <div className="lg:hidden border-t border-slate-100 bg-slate-50/80 px-3 sm:px-6 py-1.5 flex items-center justify-between gap-2 text-[11px]">
              <div className="flex items-center gap-2 min-w-0 truncate">
                <span className="font-num text-slate-500 shrink-0">{overview.trade_date}</span>
                <span
                  className={`px-1.5 py-0.2 rounded font-semibold shrink-0 ${
                    overview.freshness_tag === "盘中实时"
                      ? "bg-red-50 text-red-700"
                      : "bg-slate-200/70 text-slate-600"
                  }`}
                >
                  {overview.freshness_tag}
                </span>
                <span className="text-slate-500 truncate">{overview.data_source_label}</span>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <span className="font-num font-bold text-slate-700">
                  单票≤{overview.account.effective_single_cap}%
                </span>
                <span
                  className={`w-2 h-2 rounded-full ${wsConnected ? "bg-emerald-500" : "bg-slate-400"}`}
                  title={wsConnected ? "实时通道" : "重连中"}
                />
              </div>
            </div>
          )}
        </header>
      </div>

      {/* Main Content Layout with Refined Sidebar */}
      <div className="flex-1 max-w-7xl w-full mx-auto px-3 sm:px-6 py-4 sm:py-6 flex gap-6">
        <aside className="hidden md:flex flex-col w-52 shrink-0">
          <nav
            aria-label="主导航"
            className="sticky top-[calc(var(--app-header-height,3.5rem)+1.5rem)] max-h-[calc(100dvh-var(--app-header-height,3.5rem)-3rem)] space-y-4 overflow-y-auto"
          >
            <div className="space-y-1">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active = pathname === item.href;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    aria-current={active ? "page" : undefined}
                    className={`btn-tactile flex items-center justify-between px-3 py-2.5 rounded-xl text-[13px] font-semibold transition-all ${
                      active
                        ? "bg-slate-900 text-white shadow-sm"
                        : "text-slate-600 hover:bg-white/80 hover:text-slate-900"
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      <Icon className={`w-4 h-4 shrink-0 ${active ? "text-red-400" : "text-slate-400"}`} />
                      <span>{item.label}</span>
                    </span>
                    {active && <ChevronRight className="w-3.5 h-3.5 text-slate-400" />}
                  </Link>
                );
              })}
            </div>

            {overview && (
              <div className="card-surface p-3.5 text-xs space-y-2.5">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] font-bold tracking-wide text-slate-500 uppercase">
                    风控红线
                  </span>
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                      isP0Veto
                        ? "bg-red-50 text-red-700"
                        : "bg-emerald-50 text-emerald-700"
                    }`}
                  >
                    {isP0Veto ? "防守" : "允许"}
                  </span>
                </div>

                <div className="space-y-1.5 pt-1 border-t border-slate-100">
                  <div className="flex justify-between text-slate-500">
                    <span>周期分档</span>
                    <span className="font-bold text-slate-900">{overview.risk.cycle_label}</span>
                  </div>
                  <div className="flex justify-between text-slate-500">
                    <span>总仓位上限</span>
                    <span className="font-num font-bold text-slate-900">≤ {totalCap}%</span>
                  </div>
                  <div className="flex justify-between text-slate-500">
                    <span>有效单票上限</span>
                    <span className="font-num font-bold text-red-600">
                      ≤ {overview.account.effective_single_cap}%
                    </span>
                  </div>
                </div>

                {/* Position utilization meter */}
                <div className="pt-1.5 border-t border-slate-100 space-y-1">
                  <div className="flex justify-between text-[11px] text-slate-400">
                    <span>已用仓位</span>
                    <span className="font-num text-slate-600">{usedPct.toFixed(1)}%</span>
                  </div>
                  <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all duration-300 ${
                        usedPct > totalCap ? "bg-red-600" : "bg-slate-800"
                      }`}
                      style={{ width: `${Math.min(100, usedPct)}%` }}
                    />
                  </div>
                </div>

                {overview.account.cooling_off_active && (
                  <div className="rounded-lg bg-amber-50 border border-amber-200/80 px-2.5 py-1.5 text-[11px] text-amber-800 font-semibold">
                    冷静期生效：单票上限已减半
                  </div>
                )}
              </div>
            )}
          </nav>
        </aside>

        <main className="flex-1 min-w-0 animate-enter">{children}</main>
      </div>

      {/* Mobile Bottom PWA Navigation */}
      <nav
        aria-label="移动端底部导航"
        className="md:hidden fixed bottom-0 inset-x-0 z-40 grid grid-cols-6 bg-white/95 backdrop-blur-md border-t border-slate-200 px-2 pt-1.5 pb-[calc(0.375rem+env(safe-area-inset-bottom))]"
      >
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = pathname === item.href;
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? "page" : undefined}
              aria-label={item.label}
              className={`flex min-h-11 flex-col items-center justify-center gap-0.5 px-1 py-1 rounded-xl text-[11px] font-semibold transition-colors ${
                active ? "text-red-600 bg-red-50/70" : "text-slate-500"
              }`}
            >
              <Icon className="w-5 h-5" />
              <span>{item.shortLabel}</span>
            </Link>
          );
        })}
      </nav>

      {/* Foreground Live WebSocket Alert Toasts */}
      {toasts.length > 0 && (
        <div className="fixed bottom-20 md:bottom-5 right-4 z-50 flex flex-col gap-2 max-w-sm w-[calc(100vw-2rem)]">
          {toasts.map((t) => (
            <div
              key={t.id}
              className="card-surface p-3.5 shadow-xl animate-enter"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span
                    className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                      t.level === "P0"
                        ? "bg-red-600 text-white"
                        : t.level === "P1"
                          ? "bg-amber-600 text-white"
                          : "bg-slate-900 text-white"
                    }`}
                  >
                    {t.level}
                  </span>
                  <span className="text-xs font-bold text-slate-900">{t.title}</span>
                </div>
                <button
                  type="button"
                  onClick={() => dismissToast(t.id)}
                  className="text-slate-400 hover:text-slate-600 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
              <p className="mt-1.5 text-xs text-slate-600 leading-relaxed">{t.body}</p>
              <div className="mt-1.5 text-[11px] text-slate-400">{t.source_footer}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
