"use client";

import { useMemo } from "react";
import { Download } from "lucide-react";
import { Segments } from "@/components/Investing";
import { direction, number, percent, type Allocation } from "@/lib/investing";
import { useView } from "@/lib/resource";

const values = [["annual_pct", "年化"], ["drawdown_pct", "最大回撤"]] as const;
type Measure = typeof values[number][0];

function formatted(mix: string) {
  return mix.includes("/") ? mix.split("/").map(n => n + "%").join(" / ") : mix;
}

function csv(study: Allocation) {
  const rows: (string | number | null)[][] = [[
    "验证起点", "截至", "年份", "类型", "沪深300占比(%)", "黄金占比(%)", "国债占比(%)",
    "训练首日", "训练末日", "训练期扣费年化(%)", "训练期最大回撤(%)", "满足回撤筛选", "当年入选",
    "当年累计收益(%)", "当年相对均衡(百分点)", "区间扣费年化(%)", "区间最大回撤(%)", "成本压力年化(%)", "期末资产(元)",
  ]];
  for (const period of Object.values(study.periods)) {
    const base = period.runs[study.base];
    for (const row of study.choices) {
      if (row.year < Number(period.start.slice(0,4))) continue;
      for (const [key, run] of Object.entries(period.runs)) {
        const rolling = key === study.rolling;
        const mix = rolling ? row.chosen : key;
        const training = row.candidates[mix];
        rows.push([period.start, period.end, row.year, rolling ? key : "固定配置", ...mix.split("/"),
          row.start, row.end, training.annual_pct, training.drawdown_pct, training.drawdown_pct >= -study.max_loss ? "是" : "否",
          mix === row.chosen ? "是" : "否", run.yearly[row.year], +(run.yearly[row.year] - base.yearly[row.year]).toFixed(4),
          run.annual_pct, run.drawdown_pct, run.stress_annual_pct, run.ending_value]);
      }
    }
  }
  return "data:text/csv;charset=utf-8," + encodeURIComponent("\uFEFF" + rows.map(r => r.join(",")).join("\r\n") + "\r\n");
}

export default function AllocationStudy({ study }: { study: Allocation }) {
  const starts = Object.keys(study.periods).map(k => [k, k + " 起"] as const);
  const [start, setStart] = useView("allocation-start", starts[0][0]);
  const [mode, setMode] = useView<Measure>("allocation-measure", "annual_pct");
  const [selected, select] = useView("allocation-mix", study.base);
  const [focus, setFocus] = useView("allocation-year", study.choices.at(-1)!.year);
  const href = useMemo(() => csv(study), [study]);
  const period = study.periods[start] || study.periods[starts[0][0]];
  const { runs } = period;
  const rows = study.choices.filter(x => x.year >= Number(start)).reverse();
  const choice = rows.find(x => x.year === focus) || rows[0];
  const training = choice.candidates[choice.chosen];
  const base = runs[study.base], rolling = runs[study.rolling];
  const compared = [...new Set([study.rolling, study.base, selected])];
  const label = (key: string) => key === study.rolling ? key : key === study.base ? "固定均衡" : "固定 " + key;
  const wins = rows.filter(x => rolling.yearly[x.year] > base.yearly[x.year]).length;
  const lastYear = period.end.slice(0,4);
  const fixed = Object.keys(runs).filter(k => k !== study.rolling);
  const column = (i: number) => [...new Set(fixed.map(k => k.split("/")[i]))].sort((a,b) => +a - +b);
  const gold = column(1);
  const extra = rolling.annual_pct != null && base.annual_pct != null ? rolling.annual_pct - base.annual_pct : null;
  return <section className="panel list-panel allocation" id="allocation">
    <div className="row-between wrap">
      <h2>股、金、债配置对照 <span className="tag neutral">探索</span></h2>
      <div className="tools">
        <Segments items={starts} value={start} label="配置回放起点" set={setStart} />
        <a href={href} download={"allocation-" + period.end + ".csv"} className="text-btn"><Download />全部配置 CSV</a>
      </div>
    </div>
    <p className="footnote">每年按此前 {study.train_years} 个完整年份的扣费年化重选比例，训练期最大回撤限 {study.max_loss}%。
      选定后全年按月再平衡，与固定 40% 沪深300、30% 黄金、30% 国债比较。这里单独选择起点。</p>
    <div className="table-scroll">
      <table className="clean-table numeric mix-comparison">
        <thead><tr><th>配置方式</th><th>扣费年化</th><th>最大回撤</th><th>15 bp 年化</th><th>累计收益</th><th>期末资产（元）</th></tr></thead>
        <tbody>{compared.map(key => {
          const run = runs[key];
          return <tr key={key} data-selected={key === selected}>
            <td>{label(key)}</td>
            <td className={direction(run.annual_pct)}>{percent(run.annual_pct)}</td>
            <td>{percent(run.drawdown_pct)}</td><td>{percent(run.stress_annual_pct)}</td>
            <td>{percent(run.return_pct)}</td><td>{number(run.ending_value)}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    <details className="mix-more">
      <summary>查看累计收益、成本压力与期末资产</summary>
      {compared.map(key => <div key={key}><strong>{label(key)}</strong><dl>
        <div><dt>累计收益</dt><dd>{percent(runs[key].return_pct)}</dd></div>
        <div><dt>15 bp 年化</dt><dd>{percent(runs[key].stress_annual_pct)}</dd></div>
        <div><dt>期末资产</dt><dd>¥{number(runs[key].ending_value)}</dd></div>
      </dl></div>)}
    </details>
    <p className="mix-insight" aria-live="polite">{period.start} 至 {period.end}，逐年重选在 {rows.length} 个年度中有 {wins} 个跑赢固定均衡。
      {extra !== null && <>区间年化差 {extra > 0 ? "+" : ""}{number(extra)} 个百分点，最大回撤
        {rolling.drawdown_pct < base.drawdown_pct ? "加深" : "减轻"} {number(Math.abs(rolling.drawdown_pct - base.drawdown_pct))} 个百分点。</>}</p>
    <div className="mix-grid">
      <div>
        <div className="row-between wrap">
          <h3>九种固定比例</h3>
          <Segments items={values} value={mode} set={setMode} label="固定比例指标" />
        </div>
        <div className="mix-table" role="group" aria-label="纵向沪深300、横向黄金，选择固定比例">
          <span>股 ＼ 金</span>{gold.map(g => <span key={g}>{g}%</span>)}
          {column(0).map(s => <div className="mix-row" key={s}>
            <span>{s}%</span>
            {gold.map(g => {
              const key = [s,g,100 - Number(s) - Number(g)].join("/");
              const value = runs[key][mode];
              return <button type="button" key={key} aria-pressed={key === selected}
                aria-label={`沪深300 ${s}%，黄金 ${g}%，国债 ${100-Number(s)-Number(g)}%，${percent(value)}`}
                className={direction(value)} onClick={() => select(key)}>{percent(value)}</button>;
            })}
          </div>)}
        </div>
        <p className="mix-selection" aria-live="polite">股 / 金 / 债　<b>{formatted(selected)}</b></p>
        <p className="footnote">选择格子，将固定比例加到上表。每格均从 20 万元独立开始，使用相同的开盘价、整手和费用规则。</p>
      </div>
      <div>
        <div className="row-between wrap"><h3>逐年重选记录</h3><span className="muted">选择年份查看当时依据</span></div>
        <div className="table-scroll">
          <table className="clean-table numeric compact mix-records">
            <thead><tr><th>年份</th><th>股 / 金 / 债</th><th>当年收益</th><th>固定均衡</th></tr></thead>
            <tbody>{rows.map(row =>
              <tr key={row.year} data-selected={row === choice}>
                <td><button className="table-link" aria-pressed={row === choice} onClick={() => setFocus(row.year)}>
                  {row.year}{String(row.year) === lastYear && "*"}</button></td>
                <td>{row.chosen}</td>
                <td className={direction(rolling.yearly[row.year])}>{percent(rolling.yearly[row.year])}</td>
                <td>{percent(base.yearly[row.year])}</td>
              </tr>)}</tbody>
          </table>
        </div>
        <p className="footnote mix-training" aria-live="polite">{choice.year} 年使用 {choice.start} 至 {choice.end} 的数据。
          {choice.qualified} 组通过筛选，入选组合的训练期年化 {percent(training.annual_pct)}，最大回撤 {percent(training.drawdown_pct)}。</p>
      </div>
    </div>
    <p className="footnote">* {lastYear} 年统计至 {period.end}。各年资金连续结转。训练期回撤约束无法限制以后亏损。
      若没有配置达标，取训练期回撤最小的一组。规则在看过历史数据后设定，未纳入盘前登记。</p>
  </section>;
}
