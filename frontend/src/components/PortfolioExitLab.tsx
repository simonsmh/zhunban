"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { fmtCurrency, fmtNumber, fmtSignedPct, pctColorClass } from "@/lib/format";
import type { ExitBacktestResult, ExitTrackingParameters, ExitTrackingProfile } from "@/lib/types";

const fields: Array<{
  key: keyof ExitTrackingParameters;
  label: string;
  min: number;
  max: number;
  step: number;
}> = [
  { key: "weak_open_pct", label: "弱势低开阈值（%）", min: -10, max: 0, step: 0.1 },
  { key: "strong_open_pct", label: "强势高开阈值（%）", min: 0.1, max: 10, step: 0.1 },
  { key: "weak_wait_minutes", label: "弱势观察（分钟）", min: 0, max: 30, step: 1 },
  { key: "flat_wait_minutes", label: "平开观察（分钟）", min: 0, max: 30, step: 1 },
  { key: "flat_target_pct", label: "平开转强所需涨幅（%）", min: 0.1, max: 10, step: 0.1 },
];

const inputClass = "mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-sm text-slate-900";
const secondaryButton = "rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50";
const primaryButton = "rounded-lg bg-slate-900 px-3 py-2 text-xs font-semibold text-white hover:bg-slate-700 disabled:opacity-50";

function errorMessage(error: unknown, fallback: string): string {
  const detail = (error as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") return detail[0].msg;
  return fallback;
}

type ParameterDraft = Record<keyof ExitTrackingParameters, string>;

function toDraft(parameters: ExitTrackingParameters): ParameterDraft {
  return {
    weak_open_pct: String(parameters.weak_open_pct),
    strong_open_pct: String(parameters.strong_open_pct),
    weak_wait_minutes: String(parameters.weak_wait_minutes),
    flat_wait_minutes: String(parameters.flat_wait_minutes),
    flat_target_pct: String(parameters.flat_target_pct),
  };
}

function toParameters(draft: ParameterDraft): ExitTrackingParameters | null {
  const invalid = fields.some(({ key, min, max, step }) => {
    const value = Number(draft[key]);
    return !draft[key].trim() || !Number.isFinite(value) || value < min || value > max || (step === 1 && !Number.isInteger(value));
  });
  if (invalid) return null;
  return {
    weak_open_pct: Number(draft.weak_open_pct),
    strong_open_pct: Number(draft.strong_open_pct),
    weak_wait_minutes: Number(draft.weak_wait_minutes),
    flat_wait_minutes: Number(draft.flat_wait_minutes),
    flat_target_pct: Number(draft.flat_target_pct),
  };
}

export function PortfolioExitLab({ onSaved }: { onSaved: () => void }) {
  const [profile, setProfile] = useState<ExitTrackingProfile | null>(null);
  const [draft, setDraft] = useState<ParameterDraft | null>(null);
  const [csv, setCsv] = useState<{ name: string; text: string } | null>(null);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [horizon, setHorizon] = useState("30");
  const [running, setRunning] = useState<"save" | "compare" | "optimize" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExitBacktestResult | null>(null);
  const replay = useRef<{ windowKey: string; id: string } | null>(null);

  useEffect(() => {
    let active = true;
    api.getExitTracking().then((config) => {
      if (active) {
        setProfile(config);
        setDraft(toDraft(config.parameters));
      }
    }).catch(() => {
      if (active) setError("无法加载跟踪参数，请刷新后重试。");
    });
    return () => { active = false; };
  }, []);

  const parameters = draft ? toParameters(draft) : null;

  async function save() {
    if (!parameters || !profile) return;
    setRunning("save");
    setError(null);
    setNotice(null);
    try {
      const saved = await api.saveExitTracking(parameters);
      setProfile({ ...profile, parameters: saved });
      setDraft(toDraft(saved));
      setNotice("已保存。持仓跟踪与 P1 提醒使用这组参数。");
      onSaved();
    } catch (failure) {
      setError(errorMessage(failure, "保存跟踪参数失败。"));
    } finally {
      setRunning(null);
    }
  }

  async function loadCsv(file: File | undefined) {
    replay.current = null;
    setCsv(null);
    setError(null);
    setResult(null);
    if (!file) return;
    if (file.size > 2_000_000) {
      setError("CSV 超过 2 MB，请按日期拆分后再导入。");
      return;
    }
    try {
      const text = await file.text();
      if (!text.trim()) setError("CSV 文件为空。");
      else setCsv({ name: file.name, text });
    } catch {
      setError("无法读取 CSV，请重新选择文件。");
    }
  }

  async function run(optimize: boolean) {
    if (!csv || !parameters || !horizon || Number(horizon) < 5 || Number(horizon) > 30 || !Number.isInteger(Number(horizon))) {
      setError("请选择分时 CSV、填写有效参数，并设定 5–30 分钟的观察时长。");
      return;
    }
    if (start && end && start > end) {
      setError("开始日期不能晚于结束日期。");
      return;
    }
    setRunning(optimize ? "optimize" : "compare");
    setError(null);
    setNotice(null);
    setResult(null);
    const options = {
      experiment: parameters,
      horizon_minutes: Number(horizon),
      start_date: start || null,
      end_date: end || null,
      optimize,
    };
    const windowKey = JSON.stringify([options.start_date, options.end_date, options.horizon_minutes]);
    const replayId = replay.current?.windowKey === windowKey ? replay.current.id : null;
    try {
      const refreshed = await (replayId
        ? api.runExitBacktest({ ...options, replay_id: replayId }).catch((failure: unknown) => {
            if ((failure as { status?: number } | null)?.status !== 410) throw failure;
            return api.runExitBacktest({ ...options, csv_text: csv.text });
          })
        : api.runExitBacktest({ ...options, csv_text: csv.text }));
      replay.current = { windowKey, id: refreshed.replay_id };
      setResult(refreshed);
    } catch (failure) {
      setError(errorMessage(failure, "回测失败，请检查 CSV 格式与分钟覆盖范围。"));
    } finally {
      setRunning(null);
    }
  }

  const rows = result ? [
    { label: "已保存基准", metrics: result.baseline },
    { label: "本次配置", metrics: result.experiment },
    ...(result.optimized ? [{ label: "寻优参数", metrics: result.optimized }] : []),
  ] : [];

  return (
    <section id="exit-tracking" className="card-surface scroll-mt-[calc(var(--app-header-height,3.5rem)+1rem)] space-y-4 p-4 sm:p-5">
      <h2 className="text-sm font-bold text-slate-900">打板策略与持仓回测</h2>
      <details className="rounded-xl border border-slate-200 p-3">
        <summary className="cursor-pointer text-sm font-semibold text-slate-800">策略说明</summary>
        <ul className="mt-3 space-y-2 text-xs leading-relaxed text-slate-600">
          <li><strong>盘前。</strong>从主板非 ST 标的建立预案，09:25 核对竞价。P0 大盘风控决定是否允许出手。</li>
          <li><strong>盘中。</strong>扫板根据逼近精确涨停价和卖盘衰减触发。封板／回封等待盘口确认。仓位受总闸门和冷静期约束。</li>
          <li><strong>持仓。</strong>在 T+1 可卖后跟踪 09:30–10:00。弱势或昨日炸板看均价线止损，强势高开看跌破均价线止盈，平开看昨收与转强阈值。</li>
          <li><strong>回测范围。</strong>使用导入的已成交入场样本，只重放次日离场。触发时按该分钟价格模拟退出，窗口末仍未触发则按末价估值并扣预计平仓费用。未模拟盘口排队、滑点与实际成交约束。</li>
        </ul>
      </details>

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-3 rounded-xl border border-slate-200 p-3.5">
          <div>
            <h3 className="text-sm font-semibold text-slate-900">跟踪参数</h3>
            <p className="mt-1 text-xs text-slate-500">表单可用于回测。保存后才应用于实盘持仓跟踪与 P1 提醒。</p>
          </div>
          {draft && profile ? (
            <>
              <div className="grid grid-cols-2 gap-2.5">
                {fields.map(({ key, label, min, max, step }) => (
                  <label key={key} className="text-xs font-medium text-slate-700">
                    {label}
                    <input type="number" min={min} max={max} step={step} value={draft[key]} className={inputClass}
                      onChange={(event) => setDraft({ ...draft, [key]: event.currentTarget.value })} />
                  </label>
                ))}
              </div>
              <div className="flex flex-wrap gap-2">
                <button type="button" className={primaryButton} disabled={!parameters || running !== null} onClick={() => void save()}>
                  {running === "save" ? "保存中…" : "保存跟踪参数"}
                </button>
                <button type="button" className={secondaryButton} onClick={() => setDraft(toDraft(profile.defaults))}>填入默认值</button>
              </div>
            </>
          ) : !error && <p className="text-xs text-slate-500">正在读取跟踪参数…</p>}
        </div>

        <div className="space-y-3 rounded-xl border border-slate-200 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-900">等时长回测与寻优</h3>
            {profile && <a className="text-xs font-semibold text-red-700 hover:underline" download="次日离场分时回测模板.csv"
              href={`data:text/csv;charset=utf-8,${encodeURIComponent("\ufeff" + profile.csv_columns.join(",") + "\n")}`}>下载 CSV 模板</a>}
          </div>
          <label className="block text-xs font-medium text-slate-700">
            导入次日分时样本（UTF-8 CSV）
            <input type="file" accept=".csv,text/csv" disabled={running !== null}
              className="mt-1 block w-full text-xs text-slate-600 file:mr-2 file:rounded-lg file:border-0 file:bg-slate-100 file:px-3 file:py-2 file:text-xs"
              onChange={(event) => void loadCsv(event.currentTarget.files?.[0])} />
          </label>
          <details className="text-xs leading-relaxed text-slate-600">
            <summary className="cursor-pointer font-semibold">CSV 填写说明</summary>
            <p className="mt-1">每个 sample_id 表示一笔入场样本。每行重复填写股票代码、买入日期、次日交易日期、买入价、股数、买入日是否封板（was_sealed 为 1 或 0）、次日昨收和开盘价。time、price、vwap 分别填写北京时间整分钟、该分钟价格和累计均价，从 09:30 起连续提供至观察结束。</p>
          </details>
          <div className="grid grid-cols-2 gap-2.5">
            <label className="min-w-0 text-xs font-medium text-slate-700">开始日期（可选）<input type="date" value={start} onChange={(event) => setStart(event.currentTarget.value)} className={inputClass} /></label>
            <label className="min-w-0 text-xs font-medium text-slate-700">结束日期（可选）<input type="date" value={end} onChange={(event) => setEnd(event.currentTarget.value)} className={inputClass} /></label>
            <label className="text-xs font-medium text-slate-700">观察时长（分钟）<input type="number" min={5} max={30} step={1} value={horizon} onChange={(event) => setHorizon(event.currentTarget.value)} className={inputClass} /></label>
          </div>
          <p className="text-xs leading-relaxed text-slate-500">从 09:30 起，对各组使用相同样本和观察时长。寻优用较早交易日搜索参数，再在等交易日数的较晚样本上比较。</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={!csv || !parameters || running !== null} className={primaryButton} onClick={() => void run(false)}>
              {running === "compare" ? "回测中…" : "运行等时长回测"}
            </button>
            <button type="button" disabled={!csv || !parameters || running !== null} className={secondaryButton} onClick={() => void run(true)}>
              {running === "optimize" ? "寻优中…" : "寻优并验证"}
            </button>
          </div>
        </div>
      </div>

      {notice && <p role="status" className="text-xs font-semibold text-emerald-700">{notice}</p>}
      {error && <p role="alert" className="text-xs font-semibold text-red-700">{error}</p>}
      {result && (
        <div aria-label="等时长回测结果" className="space-y-2 rounded-xl border border-slate-200 p-3.5">
          <h3 className="text-sm font-semibold text-slate-900">{result.training ? "样本外对比" : "等时长对比"}</h3>
          <p className="text-xs text-slate-600">
            {result.comparison.start_date} 至 {result.comparison.end_date} · {result.comparison.sessions} 个交易日 · {result.comparison.samples} 笔 · 每笔 {result.observation_minutes} 分钟
            {result.excluded_samples > 0 ? ` · 缺分钟剔除 ${result.excluded_samples} 笔` : ""}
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
                        {fields.map(({ key, label }) => <li key={key}>{label} {metrics.parameters[key]}</li>)}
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
              setNotice("已将寻优参数填入表单。确认后可保存到实盘跟踪。");
            }}>填入寻优参数</button>
          )}
          <p className="text-xs text-slate-500">净收益按当前费率扣佣金、过户费和卖出印花税。历史样本结果不代表未来表现。</p>
        </div>
      )}
    </section>
  );
}
