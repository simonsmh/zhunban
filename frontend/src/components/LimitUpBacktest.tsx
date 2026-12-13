"use client";

import { useRef, useState } from "react";
import { Download } from "lucide-react";
import { API_BASE, api } from "@/lib/api";
import { fmtCurrency, fmtNumber, fmtSignedPct, pctColorClass } from "@/lib/format";
import type { ExitBacktestCoverage, ExitBacktestResult } from "@/lib/types";
import { BacktestTimeline, defaultTimelineView, type BacktestTimelineView } from "./BacktestTimeline";
import {
  errorMessage, exitFields, ExitParameterFields, inputClass, primaryButton, secondaryButton,
  toDraft, toParameters, useExitParameterDraft,
} from "./ExitParameterFields";

const exclusionLabels: Record<ExitBacktestCoverage["excluded"][number]["reason"], string> = {
  demo: "启动演示记录",
  invalid_entry: "缺少有效涨停价、连板数，或前后交易日价格不一致",
  ambiguous_close: "炸板池收盘价仍等于涨停价，暂不归类",
  unavailable_session: "买入日或离场日超出分时覆盖，或观察尚未结束",
  missing_market: "缺少离场日行情或有效昨收",
  incomplete_window: "缺少完整的分钟价格或成交均价",
  missing_entry_market: "缺少买入日的可核验分时行情",
  unfilled_entry: "分钟行情未满足模拟买入条件",
  outside_price_range: "当日涨停价超出实验区间",
  outside_market_cap_range: "当日总市值超出实验区间",
  missing_market_cap: "缺少当日总市值",
};

const poolSources = { fuyao: "扶摇", eastmoney: "东方财富" };
const missingMinutesLabels = {
  entry: "缺少买入日分钟行情",
  exit: "缺少下一交易日分钟行情",
  pending_exit: "等待下一交易日观察窗口结束",
};
const rangeFields = {
  min_price: "最低涨停价（元）",
  max_price: "最高涨停价（元）",
  min_market_cap_yi: "最低总市值（亿元）",
  max_market_cap_yi: "最高总市值（亿元）",
} as const;
type RangeField = keyof typeof rangeFields;

function ComparisonDownload({ id, from, to }: { id: string; from: string; to: string }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    setPending(true);
    setError("");
    try {
      const response = await fetch(API_BASE + "/api/backtests/exit/ledger?timeline_id=" + encodeURIComponent(id),
        { credentials: "include", cache: "no-store", signal: AbortSignal.timeout(20000) });
      if (!response.ok) {
        setError(response.status === 410 ? "回放已过期，请重新运行回测" : "未能导出，请核对账户后重试");
        return;
      }
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await response.blob());
      a.download = "涨停回测-" + from + "-" + to + ".csv";
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch {
      setError("连接中断，请重新导出");
    } finally { setPending(false); }
  }
  return <div>
    <button type="button" className="text-btn" disabled={pending} onClick={save}>
      <Download />{pending ? "生成中…" : "逐笔对照 CSV"}
    </button>
    {error && <p role="alert" className="warning">{error}</p>}
  </div>;
}

export function LimitUpBacktest() {
  const { profile, draft, setDraft, loadError } = useExitParameterDraft();
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [minStreak, setMinStreak] = useState("1");
  const [maxStreak, setMaxStreak] = useState("");
  const [shares, setShares] = useState("100");
  const [horizon, setHorizon] = useState("30");
  const [ranges, setRanges] = useState({ min_price: "", max_price: "", min_market_cap_yi: "", max_market_cap_yi: "" });
  const [includeBroken, setIncludeBroken] = useState(true);
  const [defensiveMode, setDefensiveMode] = useState(false);
  const [running, setRunning] = useState<"compare" | "optimize" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExitBacktestResult | null>(null);
  const [coverage, setCoverage] = useState<ExitBacktestCoverage | null>(null);
  const [timelineId, setTimelineId] = useState<string | null>(null);
  const [timelineView, setTimelineView] = useState(defaultTimelineView);
  const replay = useRef<{ inputKey: string; id: string } | null>(null);

  const preset = profile?.limit_up_defensive_preset;
  const activePreset = defensiveMode ? preset : undefined;
  const parameters = activePreset ? profile?.parameters ?? null : draft ? toParameters(draft) : null;

  function applyDefensivePreset() {
    if (!preset) return;
    const selection = preset.selection;
    setRanges({
      min_price: String(selection.min_price ?? ""), max_price: String(selection.max_price ?? ""),
      min_market_cap_yi: String(selection.min_market_cap_yi ?? ""), max_market_cap_yi: String(selection.max_market_cap_yi ?? ""),
    });
    setMinStreak(String(selection.min_streak));
    setMaxStreak(String(selection.max_streak ?? ""));
    setShares(String(selection.shares));
    setHorizon(String(preset.horizon_minutes));
    setDefensiveMode(true);
    setError(null);
  }

  function openTimeline(view: BacktestTimelineView) {
    setTimelineView(view);
    window.requestAnimationFrame(() => document.getElementById("backtest-timeline-heading")?.focus());
  }

  async function run(optimize: boolean) {
    const minutes = Number(horizon);
    const minimum = Number(minStreak);
    const maximum = maxStreak ? Number(maxStreak) : null;
    const quantity = Number(shares);
    const bounds = {
      min_price: ranges.min_price ? Number(ranges.min_price) : null,
      max_price: ranges.max_price ? Number(ranges.max_price) : null,
      min_market_cap_yi: ranges.min_market_cap_yi ? Number(ranges.min_market_cap_yi) : null,
      max_market_cap_yi: ranges.max_market_cap_yi ? Number(ranges.max_market_cap_yi) : null,
    };

    if (!parameters || !Number.isInteger(minutes) || minutes < 5 || minutes > 30) {
      setError("请填写有效实验参数，并设定 5–30 分钟的观察时长。");
      return;
    }
    if (start && end && start > end) {
      setError("涨停日期的开始日期不能晚于结束日期。");
      return;
    }
    if (!Number.isSafeInteger(minimum) || minimum < 1 ||
        (maximum !== null && (!Number.isSafeInteger(maximum) || maximum < minimum))) {
      setError("请填写有效的连板数范围。");
      return;
    }
    if (!Number.isInteger(quantity) || quantity < 100 || quantity > 10_000_000 || quantity % 100 !== 0) {
      setError("每笔股数须为 100 的整数倍，最多 1000 万股。");
      return;
    }
    if (Object.values(bounds).some((value) => value !== null && (!Number.isFinite(value) || value <= 0 || value > 1_000_000))
      || (bounds.min_price !== null && bounds.max_price !== null && bounds.min_price > bounds.max_price)
      || (bounds.min_market_cap_yi !== null && bounds.max_market_cap_yi !== null && bounds.min_market_cap_yi > bounds.max_market_cap_yi)) {
      setError("请填写有效的股价和总市值区间，最低值须小于或等于最高值。");
      return;
    }

    setRunning(optimize ? "optimize" : "compare");
    setNotice(null);
    setError(null);
    setResult(null);
    setCoverage(null);
    setTimelineId(null);
    setTimelineView(defaultTimelineView);

    const sampleFilter = {
      start_date: start || null,
      end_date: end || null,
      horizon_minutes: minutes,
      limit_up: { include_broken: includeBroken, min_streak: minimum, max_streak: maximum, shares: quantity, ...bounds },
    };
    const options = { ...sampleFilter, experiment: parameters, optimize, include_timeline: true, exit_policy: activePreset?.exit_policy };
    const inputKey = JSON.stringify(sampleFilter);
    const replayId = replay.current?.inputKey === inputKey ? replay.current.id : null;
    const pullMarket = () => api.runExitBacktest({ ...options, source: "limit_up" });

    try {
      const response = await (replayId
        ? api.runExitBacktest({ ...options, replay_id: replayId }).catch((failure: unknown) => {
            if ((failure as { status?: number } | null)?.status !== 410) throw failure;
            replay.current = null;
            return pullMarket();
          })
        : pullMarket());
      if (activePreset && !response.experiment.fixed_exit) {
        setError("固定止盈止损回测暂不可用，请稍后重试。");
        return;
      }
      replay.current = { inputKey, id: response.replay_id };
      setResult(response);
      setCoverage(response.coverage ?? null);
      setTimelineId(response.timeline_id ?? null);
    } catch (failure) {
      const detail = (failure as { detail?: {
        coverage?: ExitBacktestCoverage; replay_id?: string; timeline_id?: string;
      } } | null)?.detail;
      if (detail?.coverage) setCoverage(detail.coverage);
      if (detail?.replay_id) replay.current = { inputKey, id: detail.replay_id };
      if (detail?.timeline_id) setTimelineId(detail.timeline_id);
      setError(errorMessage(failure, "回测未完成，请稍后重试。"));
    } finally {
      setRunning(null);
    }
  }

  const rows = result ? [
    { label: "账户离场规则", metrics: result.baseline, scheme: "baseline" as const },
    { label: result.experiment.fixed_exit ? "固定止盈止损" : "本次实验配置", metrics: result.experiment, scheme: "experiment" as const },
    ...(result.optimized ? [{ label: "寻优参数", metrics: result.optimized, scheme: "optimized" as const }] : []),
  ] : [];
  const comparisonPhase = result?.training ? "comparison" : "full";

  return (
    <section aria-label="涨停板回测" className="space-y-4">
      <div className="replay-form grid gap-4 lg:grid-cols-2">
        <div className="card-surface space-y-3 p-4 sm:p-5">
          <h2 className="text-sm font-bold text-slate-900">触板样本范围</h2>
          <div className="segments" role="group" aria-label="收盘样本范围">
            <button type="button" aria-pressed={includeBroken} disabled={!!running} onClick={() => setIncludeBroken(true)}>含炸板股</button>
            <button type="button" aria-pressed={!includeBroken} disabled={!!running} onClick={() => setIncludeBroken(false)}>仅收盘封板</button>
          </div>
          {!includeBroken && <p className="warning">收盘结果在挂单时未知。单看封板股会漏掉炸板亏损，仅供对照。</p>}
          <p className="text-xs leading-relaxed text-slate-600">沪深主板非 ST，日期留空时取最近 4 个可用触板日。按日终名单回看，分钟线无法还原排队顺序。</p>
          <fieldset className="grid grid-cols-2 gap-2.5" disabled={running !== null}>
            <legend className="sr-only">样本条件</legend>
            <label className="min-w-0 text-xs font-medium text-slate-700">触板开始日期
              <input type="date" value={start} max={end || undefined} onChange={(event) => setStart(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="min-w-0 text-xs font-medium text-slate-700">触板结束日期
              <input type="date" value={end} min={start || undefined} onChange={(event) => setEnd(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">最低冲击板数
              <input type="number" min={1} step={1} value={minStreak} onChange={(event) => setMinStreak(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">最高冲击板数（可选）
              <input type="number" min={minStreak || 1} step={1} value={maxStreak} onChange={(event) => setMaxStreak(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">模拟股数（每笔）
              <input type="number" min={100} max={10_000_000} step={100} value={shares} onChange={(event) => setShares(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">次日观察（分钟）
              <input type="number" min={5} max={30} step={1} value={horizon} onChange={(event) => setHorizon(event.currentTarget.value)} className={inputClass} />
            </label>
            <details className="col-span-2 text-xs text-slate-700">
              <summary className="cursor-pointer font-semibold">筛选股价和总市值{Object.values(ranges).some(Boolean) ? "（已设置）" : "（可选）"}</summary>
              <p className="mt-2 text-slate-600">使用当日涨停价及对应总市值。炸板股按收盘总市值乘以涨停价与收盘价之比折算。留空表示无该边界。</p>
              <div className="mt-2 grid grid-cols-2 gap-2.5">
                {(Object.keys(rangeFields) as RangeField[]).map((key) => (
                  <label key={key} className="text-xs font-medium text-slate-700">{rangeFields[key]}
                    <input type="number" inputMode="decimal" min="0.01" max="1000000" step="any" value={ranges[key]}
                      onChange={(event) => {
                        const value = event.currentTarget.value;
                        setRanges((current) => ({ ...current, [key]: value }));
                      }} className={inputClass} />
                  </label>
                ))}
              </div>
            </details>
          </fieldset>
          <details className="text-xs leading-relaxed text-slate-600">
            <summary className="cursor-pointer font-semibold">模拟口径</summary>
            <p className="mt-1">冲击板数按前一交易日已封住的连板数加一计算。炸板股的涨停价取前收 × 1.1，四舍五入到分。收盘分类仅用于事后分组和次日已知的离场条件。</p>
            <p className="mt-1">盘中首次在分钟行情观察到涨停时模拟挂涨停价买单。随后仅在 14:57 前有低于涨停价、且分钟成交量达到设定股数的记录时，按挂单价计入模拟成交。无法满足条件的样本保留未成交记录。</p>
            <p className="mt-1">从下一交易日 09:30 起回放离场。触发时按分钟价模拟退出，未触发按窗口末价估值，均扣除费用。分钟行情无法验证真实排队和成交。</p>
          </details>
        </div>

        <div className="card-surface space-y-3 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-bold text-slate-900">离场实验参数</h2>
            {preset && <button type="button" disabled={running !== null} className={secondaryButton}
              onClick={activePreset ? () => setDefensiveMode(false) : applyDefensivePreset}>
              {activePreset ? "切回跟踪规则" : "使用双区间防守方案"}
            </button>}
          </div>
          {activePreset ? (
            <div className="space-y-1 text-xs leading-relaxed text-slate-600">
              <p className="font-semibold text-slate-900">双区间防守方案</p>
              <p>次日相对模拟买入价 {fmtSignedPct(activePreset.fixed_exit.stop_loss_pct, 0)} 止损、{fmtSignedPct(activePreset.fixed_exit.take_profit_pct, 0)} 止盈。首次触发按分钟价模拟卖出，未触发按观察末价估值。</p>
            </div>
          ) : profile && draft ? (
            <>
              <p className="text-xs leading-relaxed text-slate-600">弱势看均价线止损，强势高开看跌破均价线止盈，平开看昨收与转强阈值。寻优用较早交易日搜索，再用等交易日数的较晚样本验证。</p>
              <ExitParameterFields draft={draft} onChange={setDraft} disabled={running !== null} />
              <button type="button" className={secondaryButton} disabled={running !== null}
                onClick={() => setDraft(toDraft(profile.defaults))}>填入默认值</button>
            </>
          ) : loadError ? <p role="alert" className="text-xs text-red-700">{loadError}</p>
            : <p className="text-xs text-slate-500">正在读取基准参数…</p>}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button type="button" disabled={!parameters || running !== null} className={primaryButton} onClick={() => void run(false)}>
          {running === "compare" ? "回测中…" : "运行等时长回测"}
        </button>
        {!activePreset && <button type="button" disabled={!parameters || running !== null} className={secondaryButton} onClick={() => void run(true)}>
          {running === "optimize" ? "寻优中…" : "寻优并验证"}
        </button>}
        {running && <span role="status" className="text-xs text-slate-500">正在准备涨停池、分时样本和结果…</span>}
      </div>

      {notice && <p role="status" className="text-xs font-semibold text-emerald-700">{notice}</p>}
      {error && <p role="alert" className="text-xs font-semibold text-red-700">{error}</p>}
      {coverage && <CoverageSummary coverage={coverage} />}
      {timelineId && <BacktestTimeline key={`${timelineId}:${timelineView.phase}`} timelineId={timelineId}
        result={result} view={timelineView} onViewChange={openTimeline} />}
      {coverage && <SampleCoverage coverage={coverage} />}

      {result && (
        <div aria-label="等时长回测结果" className="card-surface space-y-2 p-4 sm:p-5">
          <div className="row-between wrap">
            <h2>{result.training ? "样本外对比" : "等时长对比"}</h2>
            {timelineId && <ComparisonDownload key={timelineId} id={timelineId} from={result.comparison.start_date} to={result.comparison.end_date} />}
          </div>
          <p className="text-xs text-slate-600">
            离场日 {result.comparison.start_date} 至 {result.comparison.end_date} · {result.comparison.sessions} 个交易日 · {result.comparison.samples} 笔 · 每笔 {result.observation_minutes} 分钟
          </p>
          {result.experiment.fixed_exit && <p className="text-xs text-slate-500">基准与实验使用同一批筛选后的样本。</p>}
          {result.training && <p className="text-xs text-slate-500">
            训练 {result.training.start_date} 至 {result.training.end_date}（{result.training.sessions} 个交易日，{result.training.samples} 笔），试算 {result.trials} 组，以扣费净收益排序。
            {result.omitted_sessions > 0 ? "交易日为奇数，跳过中间一天以保持等长。" : ""}
          </p>}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[30rem] text-left text-xs">
              <thead className="border-b border-slate-200 text-slate-500">
                <tr><th className="py-2">参数组</th><th>净盈亏</th><th>加权净收益</th><th>胜率</th><th>触发退出</th><th>末价估值</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {rows.map(({ label, metrics, scheme }) => <tr key={label}>
                  <th scope="row" className="py-2 pr-2 font-semibold text-slate-800">
                    {label}
                    {timelineId && (timelineView.phase !== comparisonPhase || timelineView.scheme !== scheme) && (
                      <button type="button" className="ml-1 rounded px-1.5 py-1 text-xs font-semibold text-slate-600 underline underline-offset-2 hover:text-slate-900"
                        aria-label={`回放${label}`} onClick={() => openTimeline({ phase: comparisonPhase, scheme })}>回放</button>
                    )}
                    <details className="mt-0.5 font-normal text-slate-500">
                      <summary className="cursor-pointer">查看参数</summary>
                      <ul className="mt-1 space-y-0.5">
                        {metrics.fixed_exit ? <>
                          <li>止损 {fmtSignedPct(metrics.fixed_exit.stop_loss_pct, 0)}</li>
                          <li>止盈 {fmtSignedPct(metrics.fixed_exit.take_profit_pct, 0)}</li>
                        </> : exitFields.map(({ key, label }) => <li key={key}>{label} {metrics.parameters[key]}</li>)}
                      </ul>
                    </details>
                  </th>
                  <td className={pctColorClass(metrics.net_pnl)}>{fmtCurrency(metrics.net_pnl, true)}</td>
                  <td className={pctColorClass(metrics.return_pct)}>{fmtSignedPct(metrics.return_pct, 2)}</td>
                  <td>{fmtNumber(metrics.win_rate, 1, "%")}</td>
                  <td>{metrics.triggered}</td>
                  <td>{metrics.valued_at_end}</td>
                </tr>)}
              </tbody>
            </table>
          </div>
          {result.by_close && <div className="close-groups">
            <h3>按买入日收盘状态拆分</h3>
            <p>每组采用相同入场条件，展示扣费后的加权净收益。收盘状态在挂单时未知。</p>
            <table><thead><tr><th>收盘状态</th><th>笔数</th><th>基准</th><th>实验</th></tr></thead>
              <tbody>{result.by_close.map(row => <tr key={String(row.sealed)}>
                <td>{row.sealed ? "封板" : "炸板"}</td><td>{row.samples}</td>
                <td className={pctColorClass(row.baseline.return_pct)}>{fmtSignedPct(row.baseline.return_pct,2)}</td>
                <td className={pctColorClass(row.experiment.return_pct)}>{fmtSignedPct(row.experiment.return_pct,2)}</td>
              </tr>)}</tbody>
            </table>
          </div>}
          {result.optimized && (
            <button type="button" className={secondaryButton} onClick={() => {
              if (result.optimized) setDraft(toDraft(result.optimized.parameters));
              setNotice("已将寻优参数填入实验表单。");
            }}>填入寻优参数</button>
          )}
        </div>
      )}
    </section>
  );
}

function dateRange(start?: string | null, end?: string | null) {
  if (start && end) return start === end ? start : `${start} 至 ${end}`;
  return start ? `自 ${start} 起` : end ? `截至 ${end}` : "近期";
}

function CoverageSummary({ coverage }: { coverage: ExitBacktestCoverage }) {
  const days = coverage.entry_days ?? [];
  const loaded = days.filter(({ status }) => status === "loaded");
  const waiting = days.filter(({ missing_minutes }) => missing_minutes === "pending_exit").length;
  const missingPool = days.filter(({ status }) => status === "missing_pool").length;
  const missingBreak = days.filter(({ status }) => status === "missing_break_pool").length;
  const missingQuotes = days.length - loaded.length - waiting - missingPool - missingBreak;
  const { available_sessions: minutes, requested_start_date: start, requested_end_date: end } = coverage;
  const archive = coverage.archived_sessions ?? [];
  const partial = loaded.length < days.length;
  const gaps = [
    missingQuotes > 0 && `${missingQuotes} 个交易日缺少买入日或次日分钟行情`,
    waiting > 0 && `${waiting} 个交易日等待次日观察窗口结束`,
    missingBreak > 0 && `${missingBreak} 个交易日缺少炸板名单，已跳过整日`,
    missingPool > 0 && `${missingPool} 个交易日缺少涨停池`,
  ].filter(Boolean);

  return (
    <div className="card-surface space-y-2 p-4 text-xs text-slate-600 sm:p-5">
      <h2 className={`text-sm font-bold ${partial ? "text-amber-800" : "text-slate-900"}`}>
        {days.length === 0 ? "所选日期无可用样本" : partial ? "所选日期仅部分覆盖" : "回测数据覆盖"}
      </h2>
      {coverage.include_broken ? <p>包含收盘未封住的 {coverage.broken_samples ?? 0} 笔成交。结果按入场金额加权，样本可能重叠。</p>
        : <p className="text-amber-800">本次仅看收盘封板股。提前知道收盘结果会导致选择偏差。</p>}
      <p>所选触板日期 {dateRange(start, end)} · 核验到 {days.length} 个交易日</p>
      <p>
        {loaded.length ? `实际加载触板日期 ${dateRange(loaded[0].buy_date, loaded.at(-1)?.buy_date)}（${loaded.length} 个交易日）` : "暂无可加载的触板日期"}
        {" · "}纳入 {coverage.included_samples} 笔 / {coverage.included_sessions} 个离场日
      </p>
      {minutes.length > 0 && <p>可用分钟行情 {dateRange(minutes[0], minutes.at(-1))}（{minutes.length} 个交易日）</p>}
      {archive.length > 0 && <p>本地已归档 {archive.length} 个交易日 · 本次 {coverage.archived_samples ?? 0} 笔完整读取自归档</p>}
      {gaps.length > 0 && <p className="text-amber-800">{gaps.join(" · ")}</p>}
    </div>
  );
}

function SampleCoverage({ coverage }: { coverage: ExitBacktestCoverage }) {
  if (!coverage.entry_days?.length && !coverage.excluded.length) return null;
  return (
    <div className="card-surface space-y-2 p-4 text-xs text-slate-600 sm:p-5">
      {coverage.entry_days && coverage.entry_days.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold">查看每日样本来源与覆盖</summary>
          <ul className="mt-2 space-y-1">
            {coverage.entry_days.map((day) => (
              <li key={day.buy_date}>
                {day.buy_date} 触板
                {day.session_date && ` · ${day.session_date} 离场`}
                {" · "}
                {day.source ? `涨停池 ${poolSources[day.source]} · 匹配 ${day.matched ?? 0} 只`
                  : day.status === "missing_break_pool" ? "炸板池不可用，已跳过"
                  : day.status === "missing_pool" ? "缺少当日涨停池"
                  : day.missing_minutes ? missingMinutesLabels[day.missing_minutes] : "缺少买入日或次日分钟行情"}
                {day.break_source && `，其中炸板 ${day.broken_matches} 只（${poolSources[day.break_source]}）`}
              </li>
            ))}
          </ul>
        </details>
      )}
      {coverage.excluded.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold">查看排除原因（{coverage.excluded.length} 笔）</summary>
          <ul className="mt-2 space-y-1">
            {coverage.excluded.map((item) => (
              <li key={`${item.stock_code}:${item.buy_date}`}>
                {item.stock_name} {item.stock_code} · {item.buy_date} 涨停 · {item.session_date} 离场 · {exclusionLabels[item.reason]}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
