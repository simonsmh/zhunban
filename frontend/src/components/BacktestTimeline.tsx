"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { fmtCurrency, fmtSignedPct, pctColorClass } from "@/lib/format";
import type {
  BacktestTimeline as TimelineData, ExitBacktestResult, StockTimeline, StockTimelineFrame, TimelineFrame,
  TimelinePhase, TimelineProfit, TimelineScheme,
} from "@/lib/types";
import { errorMessage, exitFields, inputClass, secondaryButton } from "./ExitParameterFields";

const phaseLabels: Record<TimelinePhase, string> = { full: "完整区间", training: "训练阶段", comparison: "样本外验证" };
const schemeLabels: Record<TimelineScheme, string> = { baseline: "实盘基准", experiment: "本次实验", optimized: "寻优方案" };
const operations: Record<string, string> = {
  BUY_ORDER: "模拟买入挂单", BUY_FILL: "模拟买入成交", NO_FILL: "窗口结束 · 未成交",
  OBSERVE: "行情更新", SELL: "模拟卖出", END_MARK: "观察结束 · 按末价估值",
  LOCK_LIMIT_UP: "进入涨停锁仓",
};
const signals: Record<string, string> = {
  HOLD: "继续观察", LOCK_LIMIT_UP: "涨停锁仓",
  STOP_LOSS_NOW: "P1 弱势跌破均价线", TAKE_PROFIT_VWAP_BREAK: "P1 强势跌破均价线",
  EXIT_BELOW_ZERO: "P1 跌破昨收", EXIT_NO_STRENGTH: "P1 等待后未转强",
};
const positions: Record<string, string> = {
  PENDING: "买单待成交", HOLDING: "模拟持有", SOLD: "模拟已退出", VALUED: "窗口末估值", UNFILLED: "未建立模拟持仓",
};
const tiers: Record<string, string> = {
  WEAK_OR_BROKEN: "弱势", STRONG_GAP_UP: "强势高开", FLAT_OR_SLIGHT_UP: "平开或小幅高开",
};

type Loaded<T> = { key: string; data: T | null; error: string | null };
type TrackPoint = { moment: string; title: string; keyEvent: boolean; pnl: TimelineProfit };

export function BacktestTimeline({ timelineId, result }: { timelineId: string; result: ExitBacktestResult | null }) {
  const [phase, setPhase] = useState<TimelinePhase>("full");
  const [scheme, setScheme] = useState<TimelineScheme>("experiment");
  const [overview, setOverview] = useState<Loaded<TimelineData> | null>(null);
  const [detail, setDetail] = useState<Loaded<StockTimeline> | null>(null);
  const [sampleId, setSampleId] = useState<number | null>(null);
  const [moment, setMoment] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const [allMinutes, setAllMinutes] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);

  const viewKey = `${timelineId}:${phase}:${scheme}`;
  const stockKey = `${viewKey}:${sampleId}`;
  const currentOverview = overview?.key === viewKey ? overview : null;
  const currentDetail = detail?.key === stockKey ? detail : null;
  const sample = currentDetail?.data;
  const data = currentOverview?.data;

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

  function changePhase(next: TimelinePhase) {
    setPlaying(false);
    setSampleId(null);
    setMoment(null);
    setPhase(next);
    if (scheme === "optimized" && next !== "comparison") setScheme("experiment");
  }

  function changeScheme(next: TimelineScheme) {
    setPlaying(false);
    setScheme(next);
  }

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

  return (
    <div className="space-y-4">
      <section aria-labelledby="backtest-timeline-heading" className="card-surface space-y-4 p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 ref={heading} id="backtest-timeline-heading" tabIndex={-1}
              className="scroll-mt-[calc(var(--app-header-height,3.5rem)+1rem)] text-base font-bold text-slate-900">回测过程</h2>
            <p className="mt-1 text-xs leading-relaxed text-slate-600">北京时间 · 盘中入场按关键事件，次日逐分钟。点击标的可查看当时的行情、提示和模拟操作。</p>
          </div>
        </div>

        <div className="grid min-w-0 gap-2 sm:grid-cols-[1fr_1fr_2fr]">
          <label className="text-xs font-semibold text-slate-700">回放范围
            <select className={inputClass} value={phase} onChange={(event) => changePhase(event.currentTarget.value as TimelinePhase)}>
              <option value="full">{phaseLabels.full}</option>
              {result?.training && <option value="training">{phaseLabels.training}</option>}
              {result?.training && <option value="comparison">{phaseLabels.comparison}</option>}
            </select>
          </label>
          <label className="text-xs font-semibold text-slate-700">参数方案
            <select className={inputClass} value={scheme} onChange={(event) => changeScheme(event.currentTarget.value as TimelineScheme)}>
              <option value="experiment">{schemeLabels.experiment}</option>
              <option value="baseline">{schemeLabels.baseline}</option>
              {phase === "comparison" && result?.optimized && <option value="optimized">{schemeLabels.optimized}</option>}
            </select>
          </label>
          <label className="text-xs font-semibold text-slate-700">查看标的
            <select className={inputClass} value={sampleId ?? ""} disabled={!data?.samples.length}
              onChange={(event) => chooseSample(event.currentTarget.value === "" ? null : Number(event.currentTarget.value), null)}>
              <option value="">全局过程</option>
              {data?.samples.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} {item.code} · {item.buy_date.slice(5)}{item.filled ? "" : " · 未成交"}
                </option>
              ))}
            </select>
          </label>
        </div>

        {failure ? <p role="alert" className="text-sm text-red-700">{failure}</p>
          : waiting ? <p role="status" className="text-sm text-slate-600">正在读取时间轴…</p>
          : !active ? <p role="status" className="text-sm text-slate-600">这段日期暂无可复盘的模拟订单或分时事件。</p>
          : (
            <>
              <div className="flex flex-wrap gap-1.5" aria-label="回放日期">
                {dates.map((point) => {
                  const day = point.moment.slice(0, 10);
                  const selected = active.moment.startsWith(day);
                  return (
                    <button key={day} type="button" aria-pressed={selected} onClick={() => {
                      setPlaying(false);
                      setMoment(point.moment);
                    }} className={`${secondaryButton} min-h-9 ${selected ? "border-slate-900 bg-slate-100" : ""}`}>
                      {day}
                    </button>
                  );
                })}
              </div>

              <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/60 p-3.5 sm:p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="font-num text-xs text-slate-600">{active.moment.slice(0, 10)}</p>
                    <p className="font-num text-2xl font-bold text-slate-900">{active.moment.slice(11)}</p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <button type="button" className={secondaryButton} disabled={cursor === 0} onClick={() => seek(cursor - 1)}>上一步</button>
                    <button type="button" className={secondaryButton} disabled={points.length < 2} onClick={() => {
                      if (!nextMoment) {
                        setMoment(points[0].moment);
                        setPlaying(true);
                      } else setPlaying(!playing);
                    }}>{playing && nextMoment ? "暂停" : nextMoment ? "播放" : "重播"}</button>
                    <button type="button" className={secondaryButton} disabled={!nextMoment} onClick={() => seek(cursor + 1)}>下一步</button>
                  </div>
                </div>
                <label className="block text-xs font-medium text-slate-700">时间轴
                  <input className="block w-full accent-slate-900" type="range" min={0} max={points.length - 1} value={cursor}
                    aria-valuetext={active.moment.replace("T", " ")} onChange={(event) => seek(Number(event.currentTarget.value))} />
                </label>
                {overviewFrame && data && <MarketMoment frame={overviewFrame} data={data} onSample={(id) => chooseSample(id, active.moment)} />}
                {stockFrame && sample && <StockMoment frame={stockFrame} sample={sample} />}
                <ProfitTotals pnl={active.pnl} filled={sample?.sample.filled !== false} />
              </div>

              <div>
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-slate-900">事件时间轴</h3>
                  <button type="button" className={secondaryButton} aria-pressed={allMinutes}
                    onClick={() => setAllMinutes(!allMinutes)}>{allMinutes ? "只看关键时刻" : "显示所有时刻"}</button>
                </div>
                <ol className="max-h-72 overflow-y-auto rounded-lg border border-slate-200">
                  {points.map((point, index) => {
                    if (!allMinutes && !point.keyEvent && index !== cursor && index !== 0 && index !== points.length - 1) return null;
                    return (
                      <li key={point.moment} className="border-b border-slate-100 last:border-b-0">
                        <button type="button" aria-current={index === cursor ? "step" : undefined} onClick={() => seek(index)}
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
        <section className="card-surface space-y-2 p-4 sm:p-5">
          <h2 className="text-sm font-bold text-slate-900">寻优过程</h2>
          <p className="text-xs leading-relaxed text-slate-600">
            用 {result.training.start_date} 至 {result.training.end_date} 的 {result.training.samples} 笔训练样本试算 {result.trials} 组参数。
            下方记录训练净盈亏创出新高的轮次。随后在 {result.comparison.start_date} 至 {result.comparison.end_date} 的样本外区间验证。
            {result.omitted_sessions > 0 ? "中间一个交易日保留在完整区间回放，未参与训练和验证。" : ""}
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
            changePhase("comparison");
            setScheme("optimized");
            heading.current?.focus();
          }}>回放样本外寻优方案</button>
        </section>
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
  return (
    <div className="grid gap-2 text-xs leading-relaxed text-slate-700 sm:grid-cols-3">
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
        <div className="flex flex-wrap gap-1.5 sm:col-span-3">
          {frame.highlights.map(({ id, operation }) => (
            <button key={`${id}:${operation}`} type="button" className={secondaryButton} onClick={() => onSample(id)}>
              {data.samples[id]?.name} · {operations[operation]}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function StockMoment({ frame, sample }: { frame: StockTimelineFrame; sample: StockTimeline }) {
  return (
    <div className="grid gap-2 text-xs leading-relaxed text-slate-700 sm:grid-cols-3">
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
    <dl className="grid grid-cols-2 gap-2 border-t border-slate-200 pt-3 sm:grid-cols-4">
      {totals.map(([label, value]) => (
        <div key={label} className="rounded-lg bg-white px-2.5 py-2">
          <dt className="text-[11px] text-slate-500">{label}</dt>
          <dd className={`font-num text-base font-bold ${pctColorClass(value)}`}>{filled ? fmtCurrency(value, true) : "—"}</dd>
        </div>
      ))}
    </dl>
  );
}
