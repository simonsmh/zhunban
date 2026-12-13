"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import { Segments } from "@/components/Investing";
import { API_BASE } from "@/lib/api";
import { direction, number, percent, type EntryWindow, type HoldingMonths, type Period, type Report, type Result } from "@/lib/investing";
import { useView } from "@/lib/resource";

const durations = [["12", "12 个月"], ["24", "24 个月"], ["36", "36 个月"]] as const;

function median(returns: number[]) {
  const sorted = [...returns].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function Windows({ entries, run }: { entries: EntryWindow[]; run: Result }) {
  const [date, setDate] = useState("");
  const rule = run.id;
  const results = entries.map(e => e.runs[rule].return_pct);
  const lost = results.filter(v => v < 0).length;
  const beats = results.filter((v, i) => v > entries[i].runs.benchmark.return_pct).length;
  const low = entries[results.indexOf(Math.min(...results))];
  const selected = entries.find(e => e.start === date) || low;
  const active = selected.runs[rule];
  const years = [...new Set(entries.map(e => e.start.slice(0, 4)))];
  const byMonth = new Map(entries.map(e => [e.start.slice(0, 7), e]));
  return <>
    <dl className="entry-statistics">
      <div><dt>收益中位数</dt><dd className={direction(median(results))}>{percent(median(results))}</dd></div>
      <div><dt>期末亏损</dt><dd>{lost} / {entries.length} 次</dd></div>
      {rule !== "benchmark" && <div><dt>跑赢基准</dt><dd>{beats} / {entries.length} 次</dd></div>}
      <div><dt>最差收益</dt><dd><button className={direction(low.runs[rule].return_pct)} onClick={() => setDate(low.start)}
        aria-label={"查看最差入场月份 " + low.start.slice(0, 7)}>{percent(low.runs[rule].return_pct)}</button></dd></div>
    </dl>
    <div className="entry-years" role="group" aria-label="按入场月份查看累计收益">
      <div className="entry-year entry-axis" aria-hidden="true"><span>入场</span>
        {Array.from({length:12}, (_,i) => <span key={i}>{i+1} 月</span>)}</div>
      {years.map(year => <div className="entry-year" key={year}><strong>{year}</strong>
        {Array.from({length:12}, (_,i) => {
          const month = year + "-" + String(i+1).padStart(2,"0");
          const item = byMonth.get(month);
          if (!item) return <span key={month} className="entry-missing" aria-hidden="true">—</span>;
          const value = item.runs[rule].return_pct;
          return <button key={month} aria-pressed={item === selected}
            aria-label={month + " 入场，累计收益 " + percent(value)} className={direction(value)}
            onClick={() => setDate(item.start)}>
            <small>{i + 1} 月</small>{percent(value,1)}
          </button>;
        })}
      </div>)}
    </div>
    <div className="entry-detail" role="status">
      <strong>{selected.start} 至 {selected.end}{selected === low && <span className="tag neutral">最差入场月</span>}</strong>
      <span>{selected.days} 个交易日</span>
      <span>累计收益 <b className={direction(active.return_pct)}>{percent(active.return_pct)}</b></span>
      <span>最大回撤 <b className={direction(active.drawdown_pct)}>{percent(active.drawdown_pct)}</b></span>
      {rule !== "benchmark" && <span>基准收益 <b>{percent(selected.runs.benchmark.return_pct)}</b></span>}
    </div>
  </>;
}

export default function EntryMonths({ report, period, run }: { report: Report; period: Period; run: Result }) {
  const [months, select] = useView<HoldingMonths>("entry-months", "12");
  if (!report.entries) return null;
  const entries = report.entries.windows[months].filter(e => e.start >= run.start && e.end <= run.end);
  const skipped = report.entries.omitted.filter(s => s >= run.start && s <= run.end);
  return <section id="entries" className="panel list-panel entries" aria-label="入场月份分析">
    <div className="row-between wrap"><h2>不同月份入场</h2>
      <Segments items={durations} value={months} set={select} label="持有时长" />
    </div>
    <p>{run.label} · 每月首个交易日独立投入 {number(report.capital / 10000,0)} 万元，持有 {months} 个月。选择入场月查看扣费后累计收益与回撤。</p>
    {entries.length ? <Windows entries={entries} key={period + months + run.id} run={run} />
      : <p className="muted">区间内还没有完整的持有记录</p>}
    <div className="row-between wrap">
      <p className="footnote">按期末收盘价估值，下一交易月开始后确认完整月份。区间相互重叠，历史次数无法预测未来胜率。</p>
      {!!entries.length && <a className="text-btn" download href={API_BASE + "/api/research/entries?period=" + period + "&rule=" + run.id + "&months=" + months}>
        <Download />{entries.length} 组明细 CSV</a>}
    </div>
    {skipped.length > 0 && <p className="footnote">入场前缺少行情，跳过 {skipped.join("、")}。</p>}
  </section>;
}
