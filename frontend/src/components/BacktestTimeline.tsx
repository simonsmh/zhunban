"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, Pause, Play, RotateCcw, StepBack, StepForward } from "lucide-react";
import { api } from "@/lib/api";
import { fmtCurrency, fmtSignedPct, pctColorClass } from "@/lib/format";
import type {
  BacktestTimeline as TimelineData, ExitBacktestResult, StockTimeline, StockTimelineFrame, TimelineFrame,
  TimelinePhase, TimelineProfit, TimelineScheme,
} from "@/lib/types";
import { errorMessage, exitFields, inputClass, secondaryButton } from "./ExitParameterFields";

const phaseLabels = { training: "训练阶段", comparison: "样本外验证" };
const schemeLabels: Record<TimelineScheme, string> = { baseline: "账户离场规则", experiment: "本次实验", optimized: "寻优方案" };
const operations: Record<string, string> = {
  BUY_ORDER: "模拟买入挂单", BUY_FILL: "模拟买入成交", NO_FILL: "窗口结束 · 未成交",
  OBSERVE: "行情更新", SELL: "模拟卖出", END_MARK: "观察结束 · 按末价估值",
  LOCK_LIMIT_UP: "进入涨停锁仓",
};
const signals: Record<string, string> = {
  HOLD: "继续观察", LOCK_LIMIT_UP: "涨停锁仓",
  STOP_LOSS_NOW: "P1 弱势跌破均价线", TAKE_PROFIT_VWAP_BREAK: "P1 强势跌破均价线",
  EXIT_BELOW_ZERO: "P1 跌破昨收", EXIT_NO_STRENGTH: "P1 等待后未转强",
  STOP_LOSS_FROM_ENTRY: "触发固定止损", TAKE_PROFIT_FROM_ENTRY: "触发固定止盈",
};
const positions: Record<string, string> = {
  PENDING: "买单待成交", HOLDING: "模拟持有", SOLD: "模拟已退出", VALUED: "窗口末估值", UNFILLED: "未建立模拟持仓",
};
const tiers: Record<string, string> = {
  WEAK_OR_BROKEN: "弱势", STRONG_GAP_UP: "强势高开", FLAT_OR_SLIGHT_UP: "平开或小幅高开",
};

type Loaded<T> = { key: string; data: T | null; error: string | null };
type TrackPoint = { moment: string; title: string; keyEvent: boolean; pnl: TimelineProfit };
export type BacktestTimelineView = { phase: TimelinePhase; scheme: TimelineScheme };
export const defaultTimelineView: BacktestTimelineView = { phase: "full", scheme: "experiment" };

export function BacktestTimeline({ timelineId, result, view, onViewChange }: {
  timelineId: string;
  result: ExitBacktestResult | null;
  view: BacktestTimelineView;
  onViewChange: (view: BacktestTimelineView) => void;
}) {
  const { phase, scheme } = view;
  const alternateView = phase !== "full" || scheme !== "experiment";
  const [overview, setOverview] = useState<Loaded<TimelineData> | null>(null);
  const [detail, setDetail] = useState<Loaded<StockTimeline> | null>(null);
  const [sampleId, setSampleId] = useState<number | null>(null);
  const [moment, setMoment] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const [allMinutes, setAllMinutes] = useState(false);
  const eventList = useRef<HTMLOListElement>(null);
  const activeEvent = useRef<HTMLButtonElement>(null);
  const activeDay = useRef<HTMLButtonElement>(null);

  const viewKey = `${timelineId}:${phase}:${scheme}`;
  const stockKey = `${viewKey}:${sampleId}`;
  const currentOverview = overview?.key === viewKey ? overview : null;
  const currentDetail = detail?.key === stockKey ? detail : null;
  const sample = currentDetail?.data;
  const data = currentOverview?.data;
  const filled = useMemo(() => data?.samples.filter(item => item.filled).length ?? 0, [data]);

  useEffect(() => {
    const controller = new AbortController();
    api.getBacktestTimeline(timelineId, phase, scheme, controller.signal)
      .then((payload) => {
        if (!controller.signal.aborted) setOverview({ key: viewKey, data: payload, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setOverview({ key: viewKey, data: null, error: errorMessage(error, "时间轴读取失败。") });
      });
    return () => controller.abort();
  }, [timelineId, phase, scheme, viewKey]);

  useEffect(() => {
    if (sampleId === null) return;
    const controller = new AbortController();
    api.getBacktestStockTimeline(timelineId, phase, scheme, sampleId, controller.signal)
      .then((payload) => {
        if (!controller.signal.aborted) setDetail({ key: stockKey, data: payload, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setDetail({ key: stockKey, data: null, error: errorMessage(error, "标的时间轴读取失败。") });
      });
    return () => controller.abort();
  }, [timelineId, phase, scheme, sampleId, stockKey]);

  const points = useMemo<TrackPoint[]>(() => sampleId === null
    ? (data?.frames ?? []).map((frame) => ({
        moment: frame.moment, pnl: frame.pnl, title: summarize(frame.operations) || "行情更新",
        keyEvent: Object.keys(frame.operations).length > 0 || frame.moment.endsWith("09:30"),
      }))
    : (sample?.frames ?? []).map((frame) => ({
        moment: frame.moment, pnl: frame.pnl,
        title: frame.operation === "OBSERVE" && frame.signal === "LOCK_LIMIT_UP" ? signals.LOCK_LIMIT_UP
          : operations[frame.operation],
        keyEvent: frame.operation !== "OBSERVE" || frame.signal === "LOCK_LIMIT_UP" || frame.moment.endsWith("09:30"),
      })), [data, sample, sampleId]);

  const found = moment === null ? 0 : points.findIndex((point) => point.moment >= moment);
  const cursor = found === -1 ? points.length - 1 : found;
  const active = points[cursor];
  const nextMoment = points[cursor + 1]?.moment;
  const nextIsLast = cursor + 1 === points.length - 1;

  useEffect(() => {
    if (!playing || !nextMoment) return;
    const timer = window.setTimeout(() => {
      setMoment(nextMoment);
      if (nextIsLast) setPlaying(false);
    }, 650);
    return () => window.clearTimeout(timer);
  }, [playing, nextMoment, nextIsLast]);

  function chooseSample(id: number | null, at: string | null) {
    setPlaying(false);
    setSampleId(id);
    setMoment(at);
  }

  function seek(index: number) {
    setPlaying(false);
    setMoment(points[index].moment);
  }

  const showingDetail = sampleId !== null;
  const waiting = !currentOverview || (showingDetail && !currentDetail);
  const failure = currentOverview?.error || currentDetail?.error;
  const overviewFrame = showingDetail ? undefined : data?.frames[cursor];
  const stockFrame = showingDetail ? sample?.frames[cursor] : undefined;
  const dates = useMemo(() => points.filter((point, index) => (
    index === 0 || point.moment.slice(0, 10) !== points[index - 1].moment.slice(0, 10)
  )), [points]);
  const shortDates = dates[0]?.moment.slice(0, 4) === dates.at(-1)?.moment.slice(0, 4);
  const currentDay = active?.moment.slice(0, 10);
  const rule = scheme === "experiment" && result?.experiment.fixed_exit ? "固定止盈止损" : schemeLabels[scheme];

  useEffect(() => {
    const button = activeDay.current;
    const row = button?.parentElement;
    if (!row || !button) return;
    const bounds = row.getBoundingClientRect();
    const current = button.getBoundingClientRect();
    if (current.left < bounds.left) row.scrollLeft += current.left - bounds.left;
    else if (current.right > bounds.right) row.scrollLeft += current.right - bounds.right;
  }, [currentDay, dates]);

  // Keep the current event in view without moving the page away from the player.
  useEffect(() => {
    const list = eventList.current;
    const item = activeEvent.current;
    if (!list || !item) return;
    const frame = list.getBoundingClientRect();
    const row = item.getBoundingClientRect();
    if (row.top < frame.top) list.scrollTop += row.top - frame.top;
    else if (row.bottom > frame.bottom) list.scrollTop += row.bottom - frame.bottom;
  }, [active, allMinutes]);

  return (
    <div className="stack">
      <section aria-labelledby="backtest-timeline-heading" className="panel replay-timeline">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id="backtest-timeline-heading" tabIndex={-1}>回测过程
              <small>{phase !== "full" ? phaseLabels[phase] + " · " : result?.training ? "全部样本 · " : ""}{rule}</small>
            </h2>
            <p className="footnote">北京时间 · 买入日只展示关键事件，次日逐分钟回放。</p>
          </div>
          {alternateView && <button type="button" className={secondaryButton} onClick={() => {
            setPlaying(false);
            onViewChange(defaultTimelineView);
          }}>回到本次实验</button>}
        </div>

        <div className="replay-filter">
          <label>查看标的
            <select className={inputClass} value={sampleId ?? ""} disabled={!data?.samples.length}
              onChange={(event) => chooseSample(event.currentTarget.value === "" ? null : Number(event.currentTarget.value), null)}>
              <option value="">全局过程</option>
              {data?.samples.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} {item.code} · {item.buy_date.slice(5)}{!item.filled ? " · 未成交" : item.closed_sealed === false ? " · 收盘炸板" : " · 收盘封板"}
                </option>
              ))}
            </select>
          </label>
          {!!data?.samples.length && <p className="footnote">全部委托 {data.samples.length} 笔 · 成交 {filled} 笔 · 未成交 {data.samples.length - filled} 笔</p>}
        </div>

        {failure ? <p role="alert" className="text-sm text-red-700">{failure}</p>
          : waiting ? <p role="status" className="text-sm text-slate-600">正在读取时间轴…</p>
          : !active ? <p role="status" className="text-sm text-slate-600">这段日期暂无可复盘的模拟订单或分时事件。</p>
          : (
            <>
              <div className="short-actions replay-days" data-compact={shortDates} role="group" aria-label="回放日期">
                {dates.map((point) => {
                  const day = point.moment.slice(0, 10);
                  const selected = active.moment.startsWith(day);
                  return (
                    <button key={day} type="button" ref={selected ? activeDay : null} aria-label={day} aria-pressed={selected} onClick={() => {
                      setPlaying(false);
                      setMoment(point.moment);
                    }} className={secondaryButton}>
                      <time dateTime={day}><span>{day.slice(0, 5)}</span>{day.slice(5)}</time>
                    </button>
                  );
                })}
              </div>

              <div className="replay-player">
                <div className="row-between wrap">
                  <div>
                    <p className="footnote">{active.moment.slice(0, 10)}</p>
                    <strong>{active.moment.slice(11)}</strong>
                  </div>
                  <div className="short-actions replay-transport">
                    <button type="button" className={secondaryButton} disabled={cursor === 0} onClick={() => seek(cursor - 1)}><StepBack aria-hidden />上一步</button>
                    <button type="button" className="button primary" disabled={points.length < 2} onClick={() => {
                      if (!nextMoment) {
                        setMoment(points[0].moment);
                        setPlaying(true);
                      } else setPlaying(!playing);
                    }}>{playing && nextMoment ? <><Pause aria-hidden />暂停</> : nextMoment ? <><Play aria-hidden />播放</> : <><RotateCcw aria-hidden />重播</>}</button>
                    <button type="button" className={secondaryButton} disabled={!nextMoment} onClick={() => seek(cursor + 1)}>下一步<StepForward aria-hidden /></button>
                  </div>
                </div>
                <label className="block text-xs font-medium text-slate-700">时间轴
                  <input type="range" min={0} max={points.length - 1} value={cursor}
                    aria-valuetext={active.moment.replace("T", " ")} onChange={(event) => seek(Number(event.currentTarget.value))} />
                </label>
                <ProfitTotals pnl={active.pnl} filled={sample?.sample.filled !== false} />
                {overviewFrame && data && <MarketMoment frame={overviewFrame} data={data} onSample={(id) => chooseSample(id, active.moment)} />}
                {stockFrame && sample && <StockMoment frame={stockFrame} sample={sample} />}
              </div>

              <div>
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-slate-900">事件时间轴</h3>
                  <button type="button" className={secondaryButton} aria-pressed={allMinutes}
                    onClick={() => setAllMinutes(!allMinutes)}>{allMinutes ? "只看关键时刻" : "显示所有时刻"}</button>
                </div>
                <ol ref={eventList} className="replay-events">
                  {points.map((point, index) => {
                    if (!allMinutes && !point.keyEvent && index !== cursor && index !== 0 && index !== points.length - 1) return null;
                    return (
                      <li key={point.moment} className="border-b border-slate-100 last:border-b-0">
                        <button ref={index === cursor ? activeEvent : null} type="button" aria-current={index === cursor ? "step" : undefined} onClick={() => seek(index)}
                          className={`flex w-full flex-wrap items-center justify-between gap-x-3 gap-y-0.5 px-3 py-2 text-left text-xs ${index === cursor ? "bg-slate-100 font-semibold" : "hover:bg-slate-50"}`}>
                          <span className="font-num text-slate-600">{point.moment.replace("T", " ")}</span>
                          <span className="min-w-0 flex-1 text-slate-800">{point.title}</span>
                          <span className={`font-num ${pctColorClass(point.pnl.net)}`}>{sample?.sample.filled === false ? "—" : fmtCurrency(point.pnl.net, true)}</span>
                        </button>
                      </li>
                    );
                  })}
                </ol>
              </div>
            </>
          )}
      </section>

      {result?.training && result.optimization_progress && (
        <details className="panel space-y-2 short-disclosure replay-optimization">
          <summary>寻优过程 · {result.trials} 组参数<ChevronDown aria-hidden /></summary>
          <p className="mt-2 text-xs leading-relaxed text-slate-600">
            用 {result.training.start_date} 至 {result.training.end_date} 的 {result.training.samples} 笔训练样本试算 {result.trials} 组参数。
            下方记录训练净盈亏创出新高的轮次。随后在 {result.comparison.start_date} 至 {result.comparison.end_date} 的样本外区间验证。
            {result.omitted_sessions > 0 ? "中间一个交易日可在本次实验回放中查看，未参与训练和验证。" : ""}
          </p>
          <ol className="flex flex-wrap gap-2">
            {result.optimization_progress.map((step) => (
              <li key={step.trial} className="rounded-lg border border-slate-200 px-3 py-2 text-xs">
                <details>
                  <summary className="cursor-pointer">第 {step.trial} 组 · <span className={pctColorClass(step.net_pnl)}>{fmtCurrency(step.net_pnl, true)}</span></summary>
                  <ul className="mt-1 text-slate-600">{exitFields.map(({ key, label }) => <li key={key}>{label} {step.parameters[key]}</li>)}</ul>
                </details>
              </li>
            ))}
          </ol>
          <button type="button" className={secondaryButton} onClick={() => {
            setPlaying(false);
            onViewChange({ phase: "training", scheme: "experiment" });
          }}>回放训练样本</button>
        </details>
      )}
    </div>
  );
}

function summarize(counts: Record<string, number>, labels = operations) {
  return Object.entries(counts).map(([kind, count]) => `${labels[kind]} ${count} 笔`).join(" · ");
}

function MarketMoment({ frame, data, onSample }: {
  frame: TimelineFrame; data: TimelineData; onSample: (id: number) => void;
}) {
  const { up = 0, down = 0, flat = 0 } = frame.market;
  const sameAction = frame.highlights.length > 1 && frame.highlights.every(item => item.operation === frame.highlights[0].operation);
  return (
    <div className="replay-status grid gap-2 text-xs leading-relaxed text-slate-700 sm:grid-cols-3">
      <div>
        <strong className="block text-slate-900">行情变化</strong>
        {up + down + flat > 0
          ? `${frame.moment.endsWith("09:30") ? "较昨收" : "较上一分钟"} · 上涨 ${up} · 下跌 ${down} · 持平 ${flat}`
          : "盘中入场事件"}
      </div>
      <div><strong className="block text-slate-900">系统提示</strong>{summarize(frame.signals, signals) || "当前无次日离场提示"}</div>
      <div>
        <strong className="block text-slate-900">模拟操作</strong>
        {summarize(frame.operations) || "本分钟无新操作"}
        <p>待成交 {frame.pending} 笔 · 观察中持仓 {frame.holding} 笔</p>
      </div>
      {frame.highlights.length > 0 && (
        <div className="replay-highlights flex flex-wrap gap-1.5 sm:col-span-3" data-same-action={sameAction}>
          {frame.highlights.map(({ id, operation }) => (
            <button key={`${id}:${operation}`} type="button" className={secondaryButton} onClick={() => onSample(id)}
              aria-label={data.samples[id]?.name + " · " + operations[operation]}>
              {data.samples[id]?.name}<span>· {operations[operation]}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function StockMoment({ frame, sample }: { frame: StockTimelineFrame; sample: StockTimeline }) {
  return (
    <div className="replay-status grid gap-2 text-xs leading-relaxed text-slate-700 sm:grid-cols-3">
      <div>
        <strong className="block text-slate-900">行情 · {sample.sample.name} {sample.sample.code}</strong>
        {frame.price === null ? "此时点无可展示报价" : (
          <>
            现价 ¥{Number(frame.price).toFixed(2)}
            {frame.pct !== null && ` · 较昨收 ${fmtSignedPct(frame.pct, 2)}`}
            {frame.change !== null && !frame.moment.endsWith("09:30") && ` · 较上分钟 ${fmtCurrency(Number(frame.change), true)}`}
            {frame.vwap !== null && <p>累计均价 ¥{Number(frame.vwap).toFixed(4)}</p>}
          </>
        )}
      </div>
      <div>
        <strong className="block text-slate-900">系统提示{frame.tier && ` · ${tiers[frame.tier]}`}</strong>
        {frame.signal && <span className="mr-1 font-semibold">{signals[frame.signal]}</span>}
        {frame.guidance}
      </div>
      <div>
        <strong className="block text-slate-900">模拟操作</strong>
        {frame.operation === "OBSERVE" ? positions[frame.position] : operations[frame.operation]}
        {(frame.operation === "BUY_ORDER" || frame.operation === "BUY_FILL") && sample.buy_price !== null
          && <p>{sample.shares} 股 · 限价 ¥{Number(sample.buy_price).toFixed(2)}</p>}
        {frame.operation === "SELL" && <p>按该分钟现价模拟卖出 {sample.shares} 股</p>}
        {frame.operation === "END_MARK" && <p>保留按末价计算的估值</p>}
      </div>
    </div>
  );
}

function ProfitTotals({ pnl, filled }: { pnl: TimelineProfit; filled: boolean }) {
  const totals: Array<[string, number]> = [
    ["扣费净盈亏", pnl.net], ["已实现", pnl.realized], ["持仓浮盈亏", pnl.floating], ["期末估值盈亏", pnl.valued],
  ];
  return (
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      {totals.map(([label, value]) => (
        <div key={label} className="rounded-lg bg-white px-2.5 py-2">
          <dt className="footnote">{label}</dt>
          <dd className={`font-num font-bold ${pctColorClass(value)}`}>{filled ? fmtCurrency(value, true) : "—"}</dd>
        </div>
      ))}
    </dl>
  );
}
