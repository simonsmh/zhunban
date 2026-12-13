"use client";

import { ChevronDown } from "lucide-react";
import { direction, number, percent, type Report, type Result } from "@/lib/investing";
import { useView } from "@/lib/resource";

const intervals = [["total", "整个区间"], ["drawdown", "最大回撤期"], ["underwater", "最近高点至期末"]];
const signed = (value: number) => (value > 0 ? "+" : "") + number(value);

export default function Attribution({ run, report }: { run: Result; report: Report }) {
  const [selection, choose] = useView("attribution-interval", "total");
  const summaries = run.attribution;
  if (!summaries?.total) return null;
  const key = summaries[selection] ? selection : "total";
  const current = summaries[key];
  const maximum = Math.max(...current.rows.map(r => Math.abs(r.points)), 0.0001);
  const years = Object.keys(run.yearly).reverse();
  return <section id="attribution" className="panel list-panel attribution" aria-label="收益归因">
    <div className="row-between wrap">
      <h2>收益归因</h2>
      <select aria-label="归因区间" value={key} onChange={e => choose(e.target.value)}>
        {intervals.map(([id, label]) => summaries[id] && <option value={id} key={id}>{label}</option>)}
        {years.map(y => <option key={y} value={y}>{y} 年</option>)}
      </select>
    </div>
    <div className="attribution-total" role="status">
      <strong>{run.label} <span className={direction(current.return_pct)}>{percent(current.return_pct)}</span></strong>
      <span>{current.start_close} 收盘至 {current.end} 收盘</span>
      <span>净损益 <b className={direction(current.net)}>{signed(current.net)} 元</b></span>
    </div>
    <div className="attribution-body" key={run.id + key + run.start}>
      <div className="contribution contribution-header">
        <span>基金</span><span>亏损 / 盈利</span><span>贡献（百分点）</span><span>净损益（元）</span>
      </div>
      {current.rows.map(row => <details key={row.symbol}>
        <summary className="contribution">
          <span>{report.universe[row.symbol]}<small>{row.symbol}</small></span>
          <span className="contribution-bar" aria-hidden>
            <i className={direction(row.points)} style={{ width: Math.abs(row.points) / maximum * 50 + "%" }} />
          </span>
          <b className={direction(row.points)}>{signed(row.points)}</b>
          <span>{signed(row.net)}</span><ChevronDown aria-hidden />
        </summary>
        <dl>
          <div><dt>价格损益（元）</dt><dd>{signed(row.price_pnl)}</dd></div>
          <div><dt>分红（元）</dt><dd>{number(row.dividends)}</dd></div>
          <div><dt>佣金及滑点（元）</dt><dd>{number(row.cost)}</dd></div>
          <div><dt>净损益（元）</dt><dd>{signed(row.net)}</dd></div>
          <div><dt>期末占比</dt><dd>{number(row.weight_pct)}%</dd></div>
        </dl>
      </details>)}
      {!current.rows.length && <p className="muted">区间内全程持有现金。</p>}
    </div>
    <p className="footnote">展开基金查看明细。净损益含分红，已扣佣金和滑点。每只基金的贡献为净损益除以期初资产
      ¥{number(current.initial)}，各项相加约等于区间收益率。期末现金及应收款占 {number(current.cash_pct)}%。</p>
  </section>;
}
