"use client";

import { useEffect, useRef, useState } from "react";
import { ChevronDown, Download, Play, SlidersHorizontal } from "lucide-react";
import { API_BASE, api } from "@/lib/api";
import { fmtCurrency, fmtNumber, fmtSignedPct, pctColorClass } from "@/lib/format";
import type { ExitBacktestCoverage, ExitBacktestResult } from "@/lib/types";
import { BacktestTimeline, defaultTimelineView, type BacktestTimelineView } from "./BacktestTimeline";
import { Segments } from "./Investing";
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

const sampleTypes = [["all", "含炸板股"], ["sealed", "仅收盘封板"]] as const;

function boundsText(low?: string | number | null, high?: string | number | null) {
  if (!low) return high ? "≤ " + high : "不限";
  if (!high) return "≥ " + low;
  return low === high ? String(low) : low + "–" + high;
}

function revealHeading(id: string) {
  const heading = document.getElementById(id);
  if (!heading?.getClientRects().length) return;
  heading.focus({ preventScroll: true });
  heading.scrollIntoView({ block: "start" });
}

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
    <button type="button" className="button" disabled={pending} onClick={save}>
      <Download />{pending ? "生成中…" : "逐笔对照 CSV"}
    </button>
    {error && <p role="alert" className="warning">{error}</p>}
  </div>;
}

export function LimitUpBacktest() {
  const { profile, draft, setDraft, loadError, retry } = useExitParameterDraft();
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
  const [lastRun, setLastRun] = useState("");
  const editor = useRef<HTMLDetailsElement>(null);
  const replay = useRef<{ inputKey: string; id: string } | null>(null);

  const preset = profile?.limit_up_defensive_preset;
  const activePreset = defensiveMode ? preset : undefined;
  const parameters = activePreset ? profile?.parameters ?? null : draft ? toParameters(draft) : null;
  const accountRule = !activePreset && profile && parameters && exitFields.every(({ key }) => parameters[key] === profile.parameters[key]);
  const formKey = JSON.stringify([start, end, minStreak, maxStreak, shares, horizon, ranges, includeBroken, defensiveMode, parameters]);

  useEffect(() => {
    if (result) revealHeading("backtest-result-heading");
  }, [result]);

  function clearMessages() {
    setError(null);
    setNotice(null);
  }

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
    clearMessages();
  }

  function openTimeline(view: BacktestTimelineView) {
    setTimelineView(view);
    window.requestAnimationFrame(() => revealHeading("backtest-timeline-heading"));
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
    setLastRun(formKey);
    clearMessages();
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

  const dates = start ? dateRange(start, end) : (end ? "截至 " + end + " 的" : "") + "近 4 个可用触板日";
  const hasRanges = Object.values(ranges).some(Boolean);
  const changed = Boolean(result || coverage || timelineId) && lastRun !== formKey;
  const presetResetsSample = preset && (
    minStreak !== String(preset.selection.min_streak) || maxStreak !== String(preset.selection.max_streak ?? "") ||
    shares !== String(preset.selection.shares) || horizon !== String(preset.horizon_minutes)
  );
  const adjustedPreset = activePreset && (presetResetsSample || (Object.keys(rangeFields) as RangeField[])
    .some(key => ranges[key] !== String(activePreset.selection[key] ?? "")));

  function fillOptimized() {
    if (!result?.optimized) return;
    setDraft(toDraft(result.optimized.parameters));
    if (editor.current) editor.current.open = true;
    setError(null);
    setNotice("已将寻优参数填入实验表单。重新运行可查看新结果。");
    window.requestAnimationFrame(() => revealHeading("experiment-heading"));
  }

  return (
    <section aria-label="涨停板回测" className="stack">
      <div className="panel replay-form">
        <div className="replay-overview">
          <div>
            <div className="row-between wrap">
              <h2>触板样本范围</h2>
              <fieldset disabled={running !== null}>
                <Segments label="收盘样本范围" items={sampleTypes} value={includeBroken ? "all" : "sealed"}
                  set={value => { setIncludeBroken(value === "all"); clearMessages(); }} />
              </fieldset>
            </div>
            <p className="replay-sample">{dates} · <span>每笔 {shares || "—"} 股</span> · <span>次日 {horizon || "—"} 分钟</span></p>
            <p className="muted">沪深主板非 ST 股票。{includeBroken
              ? "含盘中触及涨停、收盘未封住的股票（炸板股）。"
              : "只看收盘仍封住涨停的股票。"}</p>
            {(hasRanges || minStreak !== "1" || maxStreak) && <p className="muted">
              {[
                (minStreak !== "1" || maxStreak) && "冲击板数 " + boundsText(minStreak, maxStreak),
                (ranges.min_price || ranges.max_price) && "涨停价 " + boundsText(ranges.min_price, ranges.max_price) + " 元",
                (ranges.min_market_cap_yi || ranges.max_market_cap_yi) &&
                  "总市值 " + boundsText(ranges.min_market_cap_yi, ranges.max_market_cap_yi) + " 亿元",
              ].filter(Boolean).join(" · ")}
            </p>}
            {!includeBroken && <p className="warning" role="status">挂单时还不知道收盘结果。只看封板股会漏掉炸板亏损，仅供对照。</p>}
          </div>

          <div>
            <div className="row-between wrap">
              <h2>{adjustedPreset ? "固定止盈止损" : activePreset ? "双区间防守方案" : "次日离场规则"}</h2>
              {preset && <button type="button" disabled={running !== null} className={secondaryButton}
                onClick={activePreset ? () => { setDefensiveMode(false); clearMessages(); } : applyDefensivePreset}>
                {activePreset ? "切回跟踪规则" : "使用双区间防守方案"}
              </button>}
            </div>
            {activePreset ? <>
              <p>相对模拟买入价，{fmtSignedPct(activePreset.fixed_exit.stop_loss_pct, 0)} 止损、{fmtSignedPct(activePreset.fixed_exit.take_profit_pct, 0)} 止盈。</p>
              <p className="muted">{adjustedPreset && "防守方案的样本条件已调整。"}首次触发时按分钟价模拟卖出，未触发按观察末价估值。切回跟踪规则会保留当前样本条件。</p>
            </> : profile && draft ? <>
              <p>{accountRule ? "沿用账户规则，运行后可逐笔回放。" : "用本次实验参数与账户跟踪规则对比。"}</p>
              {preset && <p className="muted">防守方案会筛选涨停价 {boundsText(preset.selection.min_price, preset.selection.max_price)} 元、
                总市值 {boundsText(preset.selection.min_market_cap_yi, preset.selection.max_market_cap_yi)} 亿元的股票，采用固定止盈止损。
                {presetResetsSample && "同时重设板数、每笔股数和观察时长。"}</p>}
            </> : loadError ? <p role="alert" className="short-error">{loadError}<button type="button" className="text-btn" onClick={retry}>重新获取</button></p>
              : <p className="muted" role="status">正在读取账户规则…</p>}
          </div>
        </div>

        <details className="short-disclosure replay-editor" ref={editor}>
          <summary><SlidersHorizontal aria-hidden />{activePreset ? "调整日期与样本条件" : "调整日期、样本与离场参数"}<ChevronDown aria-hidden /></summary>
          <div className="replay-fields" onChange={clearMessages}>
            <div>
              <h3>触板样本条件</h3>
              <p className="footnote">日期留空时取最近 4 个可用触板日。冲击板数按前日连板数加一计算。</p>
              <fieldset className="short-fields" disabled={running !== null}>
                <legend className="sr-only">样本条件</legend>
                <label>触板开始日期
                  <input type="date" value={start} max={end || undefined} onChange={event => setStart(event.currentTarget.value)} className={inputClass} />
                </label>
                <label>触板结束日期
                  <input type="date" value={end} min={start || undefined} onChange={event => setEnd(event.currentTarget.value)} className={inputClass} />
                </label>
                <label>最低冲击板数
                  <input type="number" inputMode="numeric" min={1} step={1} value={minStreak} onChange={event => setMinStreak(event.currentTarget.value)} className={inputClass} />
                </label>
                <label>最高冲击板数（可选）
                  <input type="number" inputMode="numeric" min={minStreak || 1} step={1} placeholder="不限" value={maxStreak} onChange={event => setMaxStreak(event.currentTarget.value)} className={inputClass} />
                </label>
                <label>模拟股数（每笔）
                  <input type="number" inputMode="numeric" min={100} max={10_000_000} step={100} value={shares} onChange={event => setShares(event.currentTarget.value)} className={inputClass} />
                </label>
                <label>次日观察（分钟）
                  <input type="number" inputMode="numeric" min={5} max={30} step={1} value={horizon} onChange={event => setHorizon(event.currentTarget.value)} className={inputClass} />
                </label>
              </fieldset>
            </div>
            {!activePreset && draft && profile && <div>
              <div className="row-between wrap">
                <h3 id="experiment-heading" tabIndex={-1}>离场实验参数</h3>
                <button type="button" className="text-btn" disabled={running !== null}
                  onClick={() => { setDraft(toDraft(profile.defaults)); clearMessages(); }}>填入默认值</button>
              </div>
              <p className="footnote">弱势看均价线止损，强势高开看均价线止盈，平开看昨收和转强涨幅。修改仅用于回测。</p>
              <ExitParameterFields draft={draft} onChange={setDraft} disabled={running !== null} />
              {notice && <p role="status" className="muted">{notice}</p>}
            </div>}
            <div>
              <h3>筛选股价和总市值{hasRanges ? "（已设置）" : "（可选）"}</h3>
              <p className="footnote">用当日涨停价及对应总市值。炸板股按收盘总市值乘以涨停价与收盘价之比折算。留空表示不限。</p>
              <fieldset className="short-fields" disabled={running !== null}>
                <legend className="sr-only">股价和总市值区间</legend>
                {(Object.keys(rangeFields) as RangeField[]).map(key => (
                  <label key={key}>{rangeFields[key]}
                    <input type="number" inputMode="decimal" min="0.01" max="1000000" step="any" placeholder="不限" value={ranges[key]}
                      onChange={event => {
                        const value = event.currentTarget.value;
                        setRanges(current => ({ ...current, [key]: value }));
                      }} className={inputClass} />
                  </label>
                ))}
              </fieldset>
              {hasRanges && <button type="button" className="text-btn" disabled={running !== null} onClick={() => {
                setRanges({ min_price: "", max_price: "", min_market_cap_yi: "", max_market_cap_yi: "" });
                clearMessages();
              }}>清空股价和市值筛选</button>}
            </div>
          </div>
        </details>
        {draft && !parameters && <p role="alert" className="short-error">请检查离场实验参数，填好标红的数值后再运行。</p>}

        <div className="short-actions replay-actions">
          <button type="button" disabled={!parameters || running !== null} className={primaryButton} onClick={() => void run(false)}>
            <Play aria-hidden />{running === "compare" ? "回测中…" : "运行等时长回测"}
          </button>
          {!activePreset && <button type="button" disabled={!parameters || running !== null} className={secondaryButton} onClick={() => void run(true)}>
            {running === "optimize" ? "寻优中…" : "寻优并验证"}
          </button>}
          {running ? <p role="status" className="muted">正在核对涨停池和分钟行情，计算扣费后收益…</p> :
            <p className="footnote">{activePreset ? "两种离场规则使用相同的样本与观察时长。" :
              "等时长回测比较同一批样本。寻优至少需两个交易日，先用前期样本选参数，再用等长的后期样本验证。"}</p>}
        </div>
        {error && <p role="alert" className="warning">{error}</p>}
      </div>

      {changed && <p className="warning" role="status">条件已更改。下方仍是上次运行的数据，重新运行后更新。</p>}
      {result && <BacktestResults result={result} timelineId={timelineId} onReplay={openTimeline}
        onFill={!activePreset && result.optimized ? fillOptimized : undefined} />}
      {coverage && <CoverageSummary coverage={coverage} />}
      {timelineId && <BacktestTimeline key={timelineId + ":" + timelineView.phase} timelineId={timelineId}
        result={result} view={timelineView} onViewChange={openTimeline} />}
      <div className="replay-method">
        <p className="footnote">按日终名单和真实分钟行情模拟，无法还原排队顺序。扣除佣金、过户费和印花税，按买入金额加权。资金可能重叠，不外推年化收益。</p>
        <details className="short-disclosure">
          <summary>模拟口径<ChevronDown aria-hidden /></summary>
          <p>冲击板数按前一交易日已封住的连板数加一计算。炸板股的涨停价取前收 × 1.1，四舍五入到分。收盘分类仅用于事后分组和次日已知的离场条件。</p>
          <p>分钟行情首次触及涨停时模拟挂涨停价买单。随后仅在 14:57 前出现低于涨停价、且分钟成交量达到设定股数的记录时，按挂单价计入模拟成交。未满足条件的样本保留未成交记录。</p>
          <p>从下一交易日 09:30 起回放离场。触发时按分钟价模拟退出，未触发按窗口末价估值，均扣除费用。分钟行情无法验证真实排队和成交。</p>
        </details>
      </div>
    </section>
  );
}

function BacktestResults({ result, timelineId, onReplay, onFill }: {
  result: ExitBacktestResult;
  timelineId: string | null;
  onReplay: (view: BacktestTimelineView) => void;
  onFill?: () => void;
}) {
  const { baseline, experiment, optimized, training, comparison } = result;
  const rows = [
    { label: "账户离场规则", metrics: baseline, scheme: "baseline" as const },
    { label: experiment.fixed_exit ? "固定止盈止损" : "本次实验配置", metrics: experiment, scheme: "experiment" as const },
    ...(optimized ? [{ label: "寻优参数", metrics: optimized, scheme: "optimized" as const }] : []),
  ];
  const compared = optimized ?? experiment;
  const rule = optimized ? "寻优参数" : experiment.fixed_exit ? "固定止盈止损" : "实验配置";
  const sameRule = !compared.fixed_exit && exitFields.every(({ key }) => baseline.parameters[key] === compared.parameters[key]);
  const difference = compared.return_pct - baseline.return_pct;
  const partial = result.coverage?.entry_days?.some(day => day.status !== "loaded");

  return (
    <section aria-label="等时长回测结果" className="panel replay-results">
      <div className="row-between wrap">
        <h2 id="backtest-result-heading" tabIndex={-1}>{training ? "样本外对比" : "等时长对比"}</h2>
        {timelineId && <ComparisonDownload key={timelineId} id={timelineId} from={comparison.start_date} to={comparison.end_date} />}
      </div>
      <p className="muted replay-dates">
        <span>离场日 {dateRange(comparison.start_date, comparison.end_date)}</span>
        <span>{comparison.sessions} 个交易日 · {comparison.samples} 笔 · 每笔 {result.observation_minutes} 分钟</span>
      </p>
      {(partial || result.coverage?.include_broken === false) && <p className="warning">
        {partial && "部分交易日缺少数据，未纳入对比。"}
        {result.coverage?.include_broken === false && "仅选收盘封板股，可能低估炸板风险。"}
      </p>}
      <p className="replay-conclusion">
        {sameRule ? rule + "与账户参数相同，两组结果一致。" :
          difference === 0 ? rule + "和账户规则在这批样本上的加权净收益相同。" : <>
            {optimized ? "在样本外验证中" : "在同一批样本中"}，{rule}的加权净收益比账户规则{difference > 0 ? "高" : "低"}{" "}
            <strong className={pctColorClass(difference)}>{fmtNumber(Math.abs(difference), Math.abs(difference) < 0.01 ? 4 : 2)} 个百分点</strong>。
          </>}
        {timelineId && "点“回放”可查看逐笔过程。"}
      </p>
      {training && <p className="footnote">
        训练 {dateRange(training.start_date, training.end_date)}（{training.sessions} 个交易日，{training.samples} 笔），试算 {result.trials} 组，以扣费净收益排序。
        {result.omitted_sessions > 0 ? "交易日为奇数，跳过中间一天以保持等长。" : ""}
      </p>}
      <table className="replay-comparison" aria-label="离场规则对比">
        <thead><tr><th>参数组</th><th>加权净收益</th><th>净盈亏</th><th>胜率</th><th>触发退出</th><th>末价估值</th><th>参数</th></tr></thead>
        <tbody>{rows.map(({ label, metrics, scheme }) => <tr key={scheme}>
          <th scope="row">
            <div className="short-actions">
              {label}
              {timelineId && <button type="button" className="text-btn" aria-label={"回放" + label}
                onClick={() => onReplay({ phase: training ? "comparison" : "full", scheme })}><Play aria-hidden />回放</button>}
            </div>
          </th>
          <td data-label="加权净收益"><strong className={pctColorClass(metrics.return_pct)}>{fmtSignedPct(metrics.return_pct, 2)}</strong></td>
          <td data-label="净盈亏" className={pctColorClass(metrics.net_pnl)}>{fmtCurrency(metrics.net_pnl, true)}</td>
          <td data-label="胜率">{fmtNumber(metrics.win_rate, 1, "%")}</td>
          <td data-label="触发退出">{metrics.triggered} 笔</td>
          <td data-label="末价估值">{metrics.valued_at_end} 笔</td>
          <td><details className="short-disclosure">
            <summary>查看参数<ChevronDown aria-hidden /></summary>
            <ul>
              {metrics.fixed_exit ? <>
                <li>止损 {fmtSignedPct(metrics.fixed_exit.stop_loss_pct, 0)}</li>
                <li>止盈 {fmtSignedPct(metrics.fixed_exit.take_profit_pct, 0)}</li>
              </> : exitFields.map(field => <li key={field.key}>{field.label} {metrics.parameters[field.key]}</li>)}
            </ul>
          </details></td>
        </tr>)}</tbody>
      </table>
      {onFill && <button type="button" className={secondaryButton} onClick={onFill}>填入寻优参数</button>}
      {result.by_close && <div className="close-groups">
        <h3>按买入日收盘状态拆分</h3>
        <p>每组采用相同入场条件，展示扣费后的加权净收益。收盘状态在挂单时未知。</p>
        <table><thead><tr><th>收盘状态</th><th>笔数</th><th>基准</th><th>实验</th></tr></thead>
          <tbody>{result.by_close.map(row => <tr key={String(row.sealed)}>
            <td>{row.sealed ? "封板" : "炸板"}</td><td>{row.samples}</td>
            <td className={pctColorClass(row.baseline.return_pct)}>{fmtSignedPct(row.baseline.return_pct, 2)}</td>
            <td className={pctColorClass(row.experiment.return_pct)}>{fmtSignedPct(row.experiment.return_pct, 2)}</td>
          </tr>)}</tbody>
        </table>
      </div>}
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
    <section className="panel replay-coverage">
      <h2 className={partial ? "text-amber-800" : undefined}>
        {days.length === 0 ? "所选日期无可用样本" : partial ? "所选日期仅部分覆盖" : "回测数据覆盖"}
        <small>纳入 {coverage.included_samples} 笔 · {coverage.included_sessions} 个离场日</small>
      </h2>
      {gaps.length > 0 && <p className="warning">{gaps.join(" · ")}</p>}
      {coverage.include_broken ? <p>包含收盘未封住的 {coverage.broken_samples ?? 0} 笔成交。结果按入场金额加权，样本可能重叠。</p>
        : <p className="text-amber-800">本次仅看收盘封板股。提前知道收盘结果会导致选择偏差。</p>}
      <p>{loaded.length ? `实际加载触板日期 ${dateRange(loaded[0].buy_date, loaded.at(-1)?.buy_date)}（${loaded.length} 个交易日）` : "暂无可加载的触板日期"}</p>
      {!coverage.included_samples && !!coverage.available_entry_dates?.length && <p>
        可用触板日为 {dateRange(coverage.available_entry_dates[0], coverage.available_entry_dates.at(-1))} 期间的 {coverage.available_entry_dates.length} 天。可调整日期或放宽样本筛选后重试。
      </p>}
      <details className="short-disclosure">
        <summary>查看每日样本来源与覆盖<ChevronDown aria-hidden /></summary>
        <p>所选触板日期 {dateRange(start, end)} · 核验到 {days.length} 个交易日</p>
        {minutes.length > 0 && <p>可用分钟行情 {dateRange(minutes[0], minutes.at(-1))}（{minutes.length} 个交易日）</p>}
        {archive.length > 0 && <p>本地已归档 {archive.length} 个交易日 · 本次 {coverage.archived_samples ?? 0} 笔完整读取自归档</p>}
        <ul>
          {days.map((day) => (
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
      {coverage.excluded.length > 0 && (
        <details className="short-disclosure">
          <summary>查看排除原因（{coverage.excluded.length} 笔）<ChevronDown aria-hidden /></summary>
          <ul>
            {coverage.excluded.map((item) => (
              <li key={`${item.stock_code}:${item.buy_date}`}>
                {item.stock_name} {item.stock_code} · {item.buy_date} 涨停 · {item.session_date} 离场 · {exclusionLabels[item.reason]}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
