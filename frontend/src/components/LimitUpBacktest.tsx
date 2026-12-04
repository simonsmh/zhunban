"use client";

import { useRef, useState } from "react";
import { api } from "@/lib/api";
import { fmtCurrency, fmtNumber, fmtSignedPct, pctColorClass } from "@/lib/format";
import type { ExitBacktestCoverage, ExitBacktestResult } from "@/lib/types";
import {
  errorMessage, exitFields, ExitParameterFields, inputClass, primaryButton, secondaryButton,
  toDraft, toParameters, useExitParameterDraft,
} from "./ExitParameterFields";

const exclusionLabels: Record<ExitBacktestCoverage["excluded"][number]["reason"], string> = {
  demo: "启动演示记录",
  invalid_entry: "缺少有效涨停价、连板数或入场行情不一致",
  unavailable_session: "下一交易日的观察窗口尚未结束或超出分时覆盖",
  missing_market: "缺少离场日行情或有效昨收",
  incomplete_window: "缺少完整的分钟价格或成交均价",
};

const poolSources = { fuyao: "扶摇", eastmoney: "东方财富" };

export function LimitUpBacktest() {
  const { profile, draft, setDraft, loadError } = useExitParameterDraft();
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [minStreak, setMinStreak] = useState("1");
  const [maxStreak, setMaxStreak] = useState("");
  const [shares, setShares] = useState("100");
  const [horizon, setHorizon] = useState("30");
  const [running, setRunning] = useState<"compare" | "optimize" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExitBacktestResult | null>(null);
  const [coverage, setCoverage] = useState<ExitBacktestCoverage | null>(null);
  const replay = useRef<{ inputKey: string; id: string } | null>(null);

  const parameters = draft ? toParameters(draft) : null;

  async function run(optimize: boolean) {
    const minutes = Number(horizon);
    const minimum = Number(minStreak);
    const maximum = maxStreak ? Number(maxStreak) : null;
    const quantity = Number(shares);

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

    setRunning(optimize ? "optimize" : "compare");
    setNotice(null);
    setError(null);
    setResult(null);
    setCoverage(null);

    const sampleFilter = {
      start_date: start || null,
      end_date: end || null,
      horizon_minutes: minutes,
      limit_up: { min_streak: minimum, max_streak: maximum, shares: quantity },
    };
    const options = { ...sampleFilter, experiment: parameters, optimize };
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
      replay.current = { inputKey, id: response.replay_id };
      setResult(response);
      setCoverage(response.coverage ?? null);
    } catch (failure) {
      const detail = (failure as { detail?: { coverage?: ExitBacktestCoverage; replay_id?: string } } | null)?.detail;
      if (detail?.coverage) setCoverage(detail.coverage);
      if (detail?.replay_id) replay.current = { inputKey, id: detail.replay_id };
      setError(errorMessage(failure, "回测未完成，请稍后重试。"));
    } finally {
      setRunning(null);
    }
  }

  const rows = result ? [
    { label: "已保存实盘基准", metrics: result.baseline },
    { label: "本次实验配置", metrics: result.experiment },
    ...(result.optimized ? [{ label: "寻优参数", metrics: result.optimized }] : []),
  ] : [];

  return (
    <section aria-label="涨停板回测" className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="card-surface space-y-3 p-4 sm:p-5">
          <h2 className="text-sm font-bold text-slate-900">涨停样本范围</h2>
          <p className="text-xs leading-relaxed text-slate-600">按涨停日期选取沪深主板非 ST 收盘涨停标的。日期留空时使用近期有次日分时覆盖的交易日。</p>
          <fieldset className="grid grid-cols-2 gap-2.5" disabled={running !== null}>
            <legend className="sr-only">样本条件</legend>
            <label className="min-w-0 text-xs font-medium text-slate-700">涨停开始日期
              <input type="date" value={start} max={end || undefined} onChange={(event) => setStart(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="min-w-0 text-xs font-medium text-slate-700">涨停结束日期
              <input type="date" value={end} min={start || undefined} onChange={(event) => setEnd(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">最低连板数
              <input type="number" min={1} step={1} value={minStreak} onChange={(event) => setMinStreak(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">最高连板数（可选）
              <input type="number" min={minStreak || 1} step={1} value={maxStreak} onChange={(event) => setMaxStreak(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">模拟股数（每笔）
              <input type="number" min={100} max={10_000_000} step={100} value={shares} onChange={(event) => setShares(event.currentTarget.value)} className={inputClass} />
            </label>
            <label className="text-xs font-medium text-slate-700">次日观察（分钟）
              <input type="number" min={5} max={30} step={1} value={horizon} onChange={(event) => setHorizon(event.currentTarget.value)} className={inputClass} />
            </label>
          </fieldset>
          <details className="text-xs leading-relaxed text-slate-600">
            <summary className="cursor-pointer font-semibold">模拟口径</summary>
            <p className="mt-1">按涨停收盘价模拟买入，包含一字板。从下一交易日 09:30 起按同一窗口回放。触发时按分钟价模拟退出，窗口内未触发按末价估值，均扣除费用。盘口排队、滑点、实际成交与盘中出手风控不在模拟内。</p>
          </details>
        </div>

        <div className="card-surface space-y-3 p-4 sm:p-5">
          <h2 className="text-sm font-bold text-slate-900">离场实验参数</h2>
          <p className="text-xs leading-relaxed text-slate-600">弱势看均价线止损，强势高开看跌破均价线止盈，平开看昨收与转强阈值。寻优用较早交易日搜索，再用等交易日数的较晚样本验证。</p>
          {profile && draft ? (
            <>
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
        <button type="button" disabled={!parameters || running !== null} className={secondaryButton} onClick={() => void run(true)}>
          {running === "optimize" ? "寻优中…" : "寻优并验证"}
        </button>
        {running && <span role="status" className="text-xs text-slate-500">正在准备涨停池、分时样本和结果…</span>}
      </div>

      {notice && <p role="status" className="text-xs font-semibold text-emerald-700">{notice}</p>}
      {error && <p role="alert" className="text-xs font-semibold text-red-700">{error}</p>}
      {coverage && <SampleCoverage coverage={coverage} />}

      {result && (
        <div aria-label="等时长回测结果" className="card-surface space-y-2 p-4 sm:p-5">
          <h2 className="text-sm font-bold text-slate-900">{result.training ? "样本外对比" : "等时长对比"}</h2>
          <p className="text-xs text-slate-600">
            离场日 {result.comparison.start_date} 至 {result.comparison.end_date} · {result.comparison.sessions} 个交易日 · {result.comparison.samples} 笔 · 每笔 {result.observation_minutes} 分钟
          </p>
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
                {rows.map(({ label, metrics }) => <tr key={label}>
                  <th scope="row" className="py-2 pr-2 font-semibold text-slate-800">
                    {label}
                    <details className="mt-0.5 font-normal text-slate-500">
                      <summary className="cursor-pointer">查看参数</summary>
                      <ul className="mt-1 space-y-0.5">
                        {exitFields.map(({ key, label }) => <li key={key}>{label} {metrics.parameters[key]}</li>)}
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

function SampleCoverage({ coverage }: { coverage: ExitBacktestCoverage }) {
  const entries = coverage.available_entry_dates ?? [];
  return (
    <div className="card-surface space-y-2 p-4 text-xs text-slate-600 sm:p-5">
      <p>
        {entries.length
          ? `可回放的涨停日期 ${entries[0]} 至 ${entries.at(-1)}（${entries.length} 个交易日）`
          : "当前没有涨停日期具备完整的次日分时窗口"}
        {" · "}纳入 {coverage.included_samples} 笔 / {coverage.included_sessions} 个离场日
      </p>
      {coverage.entry_days && coverage.entry_days.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold">查看每日样本来源与覆盖</summary>
          <ul className="mt-2 space-y-1">
            {coverage.entry_days.map((day) => (
              <li key={day.buy_date}>
                {day.buy_date} 涨停
                {day.session_date && ` · ${day.session_date} 离场`}
                {" · "}
                {day.source ? `${poolSources[day.source]} · 匹配 ${day.matched ?? 0} 只`
                  : day.status === "missing_pool" ? "缺少当日涨停池" : "次日分时尚未完成或超出覆盖"}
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
