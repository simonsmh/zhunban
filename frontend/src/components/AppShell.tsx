"use client";

import React, { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  AlertOctagon,
  Bell,
  Briefcase,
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
  { href: "/news", label: "公告排雷", shortLabel: "排雷", icon: Newspaper },
  { href: "/alerts", label: "告警订阅", shortLabel: "告警", icon: Bell },
];

const SCENARIOS = [
  { id: "launch_window", label: "启动发酵（允许）" },
  { id: "climax_p0_veto", label: "高潮分歧（P0熔断）" },
  { id: "ebb_nuclear", label: "退潮核按钮（P0）" },
  { id: "data_missing", label: "缺数演练（—）" },
  { id: "live_feed", label: "东财/腾讯实盘源" },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { overview, wsConnected, switchScenario, refreshOverview, toasts, dismissToast } = useMarket();
  const [switching, setSwitching] = useState(false);

  const risk = overview?.risk;
  const isP0Veto = risk?.risk_p0_veto === true;
  const isDataAnomaly = risk?.risk_data_anomaly === true;

  const handleScenarioChange = async (next: string) => {
    setSwitching(true);
    try {
      await switchScenario(next);
    } finally {
      setSwitching(false);
    }
  };

  return (
    <div className="min-h-screen flex flex-col bg-[#F7F7F5] text-slate-900 pb-20 md:pb-0">
      {/* P0 Global Risk Veto Banner (PRD 2.1, 3.1, 8.1) */}
      {isP0Veto && (
        <div
          id="p0-global-veto-banner"
          role="alert"
          className={`sticky top-0 z-50 w-full px-4 py-2.5 text-white shadow-sm ${
            isDataAnomaly ? "bg-amber-700" : "bg-red-600"
          }`}
        >
          <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-2 text-xs sm:text-sm font-medium">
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
            <div className="text-red-100 text-xs font-num">
              {risk?.veto_reasons?.join(" ｜ ")}
            </div>
          </div>
        </div>
      )}

      {/* Top Terminal Header */}
      <header className="sticky top-0 z-40 bg-white/95 backdrop-blur border-b border-slate-200">
        <div className="max-w-7xl mx-auto px-4 h-14 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <Link href="/" className="flex items-center gap-2.5 shrink-0">
              <div className="w-8 h-8 rounded-lg bg-red-600 flex items-center justify-center text-white font-bold text-sm tracking-tight shadow-xs">
                板
              </div>
              <div className="leading-tight">
                <div className="text-sm font-bold tracking-tight text-slate-900">短线台</div>
                <div className="text-[11px] text-slate-500 hidden sm:block">A股主板 10cm 量化打板终端</div>
              </div>
            </Link>

            {overview && (
              <div className="hidden lg:flex items-center gap-2 pl-3 border-l border-slate-200 text-xs">
                <span className="font-num text-slate-600">{overview.trade_date}</span>
                <span
                  className={`px-2 py-0.5 rounded-md font-medium ${
                    overview.freshness_tag === "盘中实时"
                      ? "bg-red-50 text-red-700 border border-red-200"
                      : "bg-slate-100 text-slate-600 border border-slate-200"
                  }`}
                >
                  {overview.freshness_tag}
                </span>
                <span className="text-slate-500 flex items-center gap-1">
                  <Radio className="w-3 h-3 text-slate-400" />
                  {overview.data_source_label}
                </span>
                {overview.is_snapshot_delayed && (
                  <span
                    className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 border border-amber-200 text-[11px]"
                    title="非逐笔 Level-2，存在普通快照刷新延迟"
                  >
                    快照延迟提示
                  </span>
                )}
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            {/* Interactive Scenario Switcher for live verification */}
            <label htmlFor="scenario-select" className="sr-only">
              盘面场景切换
            </label>
            <select
              id="scenario-select"
              value={overview?.scenario || "launch_window"}
              disabled={switching}
              onChange={(e) => handleScenarioChange(e.target.value)}
              className="text-xs bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5 text-slate-700 font-medium focus:outline-none focus:ring-2 focus:ring-red-500/20 focus:border-red-500 cursor-pointer"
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
              className="p-1.5 rounded-lg border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer"
              title="手动刷新快照"
            >
              <RefreshCw className={`w-4 h-4 ${switching ? "animate-spin" : ""}`} />
            </button>

            <div
              className={`hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium border ${
                wsConnected
                  ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                  : "bg-slate-100 text-slate-500 border-slate-200"
              }`}
              title={wsConnected ? "WebSocket 长连接实时推送中" : "轮询降级模式"}
            >
              {wsConnected ? <Wifi className="w-3.5 h-3.5" /> : <WifiOff className="w-3.5 h-3.5" />}
              <span>{wsConnected ? "实时通道" : "重连中"}</span>
            </div>
          </div>
        </div>
      </header>

      {/* Main Content Layout with Desktop Sidebar */}
      <div className="flex-1 max-w-7xl w-full mx-auto px-4 py-5 flex gap-5">
        <aside className="hidden md:flex flex-col w-48 shrink-0 gap-1.5">
          <nav aria-label="主导航" className="sticky top-20 flex flex-col gap-1">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active = pathname === item.href;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-sm font-medium transition-colors ${
                    active
                      ? "bg-red-600 text-white shadow-xs"
                      : "text-slate-600 hover:bg-white hover:text-slate-900"
                  }`}
                >
                  <Icon className="w-4 h-4 shrink-0" />
                  <span>{item.label}</span>
                </Link>
              );
            })}

            {overview && (
              <div className="mt-4 p-3 rounded-xl bg-white border border-slate-200 text-xs space-y-2">
                <div className="font-semibold text-slate-700">当前风控红线</div>
                <div className="flex justify-between text-slate-500">
                  <span>周期分档</span>
                  <span className="font-semibold text-slate-900">{overview.risk.cycle_label}</span>
                </div>
                <div className="flex justify-between text-slate-500">
                  <span>总仓位上限</span>
                  <span className="font-num font-semibold text-slate-900">
                    ≤ {overview.risk.total_pos_cap}%
                  </span>
                </div>
                <div className="flex justify-between text-slate-500">
                  <span>有效单票上限</span>
                  <span className="font-num font-semibold text-red-600">
                    ≤ {overview.account.effective_single_cap}%
                  </span>
                </div>
                {overview.account.cooling_off_active && (
                  <div className="pt-1.5 border-t border-slate-100 text-[11px] text-amber-700 font-medium">
                    冷静期生效：单票上限已自动减半
                  </div>
                )}
              </div>
            )}
          </nav>
        </aside>

        <main className="flex-1 min-w-0">{children}</main>
      </div>

      {/* Mobile Bottom PWA Navigation */}
      <nav
        aria-label="移动端底部导航"
        className="md:hidden fixed bottom-0 inset-x-0 z-40 bg-white/95 backdrop-blur border-t border-slate-200 px-2 py-1.5 flex items-center justify-around"
      >
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = pathname === item.href;
          return (
            <Link
              key={item.href}
              href={item.href}
              className={`flex flex-col items-center gap-0.5 px-3 py-1 rounded-lg text-[11px] font-medium ${
                active ? "text-red-600" : "text-slate-500"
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
              className={`rounded-xl border p-3.5 shadow-lg bg-white ${
                t.level === "P0"
                  ? "border-red-300 ring-1 ring-red-500/20"
                  : t.level === "P1"
                    ? "border-amber-300"
                    : "border-slate-200"
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <div className="text-xs font-bold text-slate-900">{t.title}</div>
                <button
                  type="button"
                  onClick={() => dismissToast(t.id)}
                  className="text-slate-400 hover:text-slate-600 cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
              <p className="mt-1 text-xs text-slate-600 leading-relaxed">{t.body}</p>
              <div className="mt-1.5 text-[11px] text-slate-400">{t.source_footer}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
