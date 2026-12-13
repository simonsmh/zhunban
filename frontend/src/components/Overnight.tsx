"use client";

import { useMemo, useState } from "react";
import { ChevronDown, Download } from "lucide-react";
import { Message, Refresh, Segments, SeriesChart } from "@/components/Investing";
import { API_BASE } from "@/lib/api";
import { direction, number, percent, type Point } from "@/lib/investing";
import { useResource, useView } from "@/lib/resource";

interface Stats {
  n: number; mean: number | null; median: number | null; positive: number; loss5: number;
}
interface Cohort extends Stats {
  num_days: number; day_mean: number | null; open_up: number; open_down: number; later_down: number | null;
}
interface Series {
  days: Array<{ day: string; next: string; following: string; sealed: Stats; broken: Stats }>;
  groups: { sealed: Cohort; broken: Cohort };
  difference: Stats;
  n: number;
}
interface WindowData {
  count: number; start: string; end: string; candidates: number;
  excluded: Record<string, number>; follow_excluded: Record<string, number>;
  metrics: { gap: Series; follow: Series; unlocked: Series };
}
interface Study {
  report?: { windows: Record<string, WindowData>; through: string; hash: string } | null;
  error?: string | null;
  expected?: string | null;
}

const intervals = [["gap", "收盘至次日开盘"], ["follow", "次日开盘至第三日开盘"]] as const;
const groups = [["sealed", "封板"], ["broken", "炸板"]] as const;

function ratio(n: number, total: number) {
  return total ? number(n / total * 100, 1) + "%" : "—";
}
function Delta({ value }: { value: number | null }) {
  return <span className={direction(value)}>{percent(value)}</span>;
}

function Daily({ series, follow }: { series: Series; follow: boolean }) {
  const [all, expand] = useState(false);
  const pairs = useMemo(() => series.days.filter(d => d.sealed.mean != null && d.broken.mean != null), [series]);
  const sealed = useMemo(() => pairs.map((d): Point => [d.day, d.sealed.mean!]), [pairs]);
  const broken = useMemo(() => pairs.map((d): Point => [d.day, d.broken.mean!]), [pairs]);
  if (!series.days.length) return <section className="panel"><Message text="所选区间暂无可用的逐日样本" /></section>;
  const maximum = series.days.reduce((a,b) => a.sealed.n + a.broken.n >= b.sealed.n + b.broken.n ? a : b);
  const daily = series.days.slice().reverse();
  return <>
    <div className="overview-grid overnight-grid">
      <section className="panel chart-panel">
        <h2>逐日平均涨跌幅</h2>
        <div className="legend"><span>收盘封板</span><span>收盘炸板</span></div>
        {pairs.length > 1 ?
          <SeriesChart axis points={sealed} comparison={broken} digits={2} unit="%" compareLabel="炸板"
            label="按信号日查看封板与炸板的平均价格变化" /> : <Message text="没有足够的配对交易日" />}
        <p className="chart-caption">横轴为触板日。只列两组都有有效价格的 {pairs.length} 天，每只股票在当天等权。</p>
      </section>
      <section className="panel analysis-panel">
        <h2>同日对照</h2>
        <dl className="stat-list">
          <div><dt>封板组均值更高</dt><dd>{series.difference.positive} / {series.difference.n} 天</dd></div>
          <div><dt>平均差值</dt><dd className={direction(series.difference.mean)}>
            {series.difference.mean != null && series.difference.mean > 0 && "+"}{number(series.difference.mean)} 个百分点</dd></div>
          <div><dt>样本最多的触板日</dt><dd>{maximum.day}</dd></div>
          <div><dt>当日样本占比</dt><dd>{ratio(maximum.sealed.n + maximum.broken.n, series.n)}</dd></div>
        </dl>
        <p className="footnote">逐日计算封板减炸板，再对交易日等权平均。某天触板股特别多时，按样本平均会更受当天行情影响。</p>
      </section>
    </div>
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>分日明细</h2>
        {daily.length > 5 && <button type="button" className="text-btn" aria-expanded={all} onClick={() => expand(!all)}>
          {all ? "只看最近 5 天" : "展开 " + daily.length + " 天"}<ChevronDown /></button>}</div>
      <div className="table-scroll"><table className="clean-table numeric">
        <thead><tr><th>触板日</th><th>观察至</th><th>封板样本</th><th>封板均值</th><th>炸板样本</th><th>炸板均值</th><th>差值（百分点）</th></tr></thead>
        <tbody>{(all ? daily : daily.slice(0,5)).map(d => <tr key={d.day}>
          <td>{d.day}</td><td>{follow ? d.following : d.next}</td><td>{d.sealed.n}</td><td><Delta value={d.sealed.mean} /></td>
          <td>{d.broken.n}</td><td><Delta value={d.broken.mean} /></td>
          <td>{number(d.sealed.mean == null || d.broken.mean == null ? null : d.sealed.mean - d.broken.mean)}</td>
        </tr>)}</tbody>
      </table></div>
    </section>
  </>;
}

function exclusions(map: Record<string, number>) {
  return Object.entries(map).map(([reason, n]) => reason + " " + n + " 条").join("、") || "无";
}

function Results({ report }: { report: NonNullable<Study["report"]> }) {
  const [scope, setScope] = useView("overnight-scope", "60");
  const [interval, setInterval] = useView<"gap" | "follow">("overnight-interval", "gap");
  const [exclude, setExclude] = useView("overnight-exclude", false);
  const options = Object.keys(report.windows).sort((a, b) => Number(b) - Number(a));
  if (!options.length) return <section className="panel"><Message text="暂时没有可用的隔夜观察区间" /></section>;
  const days = options.includes(scope) ? scope : options[0];
  const window = report.windows[days];
  const follow = interval === "follow";
  const metric = follow && exclude ? "unlocked" : interval;
  const series = window.metrics[metric];
  const bounds = window.metrics.follow.n - window.metrics.unlocked.n;
  return <>
    <div className="tools overnight-controls">
      <Segments items={intervals} value={interval} set={setInterval} label="价格观察区间" />
      <select value={days} onChange={e => setScope(e.target.value)} aria-label="触板天数">
        {options.map(n => <option value={n} key={n}>最近 {n} 个交易日</option>)}
      </select>
      <span className="muted">{window.start} 至 {window.end} 触板</span>
    </div>
    <section className="panel list-panel overnight-results" aria-label="分组表现">
      <div className="row-between wrap"><h2>{follow ? "次日开盘后的表现" : "隔夜跳空"}<small>{number(series.n,0)} 条观察</small></h2>
        <a className="button" download href={API_BASE + "/api/backtests/overnight/ledger?days=" + days + "&version=" + report.hash}>
          <Download />全量明细 CSV</a></div>
      {follow && <label className="check"><input type="checkbox" checked={exclude} onChange={e => setExclude(e.target.checked)} />
        剔除次日开盘即涨跌停的 {bounds} 条记录</label>}
      <div className="overnight-comparison">
        {groups.map(([key, name]) => {
          const g = series.groups[key];
          return <section key={key} className="cohort">
            <h3>{name}<small>{number(g.n,0)} 条</small></h3>
            <dl>
              <div><dt>样本平均</dt><dd><Delta value={g.mean} /></dd></div>
              <div><dt>中位数</dt><dd><Delta value={g.median} /></dd></div>
              <div><dt>交易日等权</dt><dd><Delta value={g.day_mean} /></dd></div>
              <div><dt>上涨占比</dt><dd>{ratio(g.positive, g.n)}</dd></div>
              <div><dt>跌幅 ≥ 5%</dt><dd>{ratio(g.loss5, g.n)}</dd></div>
              <div><dt>{follow ? "第三日开盘跌停" : "次日开盘涨跌停"}</dt>
                <dd>{follow ? g.later_down : g.open_up + " / " + g.open_down}</dd></div>
            </dl>
          </section>;
        })}
      </div>
      <p className="footnote">{follow
        ? "只比较连续两个开盘价，遇涨跌停可能无法买卖。即使剔除次日开盘涨跌停，第三日跌停仍保留，避免事后筛掉损失。"
        : "收盘时才能确认分组。隔夜价差在次日开盘时已经发生，不能视为次日入场可获得的收益。"}
        未模拟成交、扣费或年化。</p>
    </section>
    <Daily key={metric + days} series={series} follow={follow} />
    <details className="panel methodology">
      <summary>样本范围与缺失说明<ChevronDown /></summary>
      <p>同花顺扶摇的涨停、炸板池与不复权日线。信号日为触板当天，次日和第三日按交易日历顺延。为便于比较，两种观察采用同一批信号日，行情核验至 {report.through}。</p>
      <p>沪深主板剔除 ST 和标记为新股的记录，共 {window.candidates} 条。核对前收、涨停价、当日最高价与收盘价，使用前复权价与原价的差额变化筛查除权等异常。未通过隔夜核验的记录包括{exclusions(window.excluded)}。后续观察另排除{exclusions(window.follow_excluded)}。</p>
      <p>同一证券可能多次出现。各日样本相关，不能把记录条数当作独立试验次数。全量 CSV 含所选区间的入选记录、特殊开盘状态及排除原因。数据摘要 <code>{report.hash}</code></p>
    </details>
  </>;
}

export default function Overnight({ visible }: { visible: boolean }) {
  const { data, error, refresh, busy } = useResource<Study>("/api/backtests/overnight", 300000);
  if (!visible) return null;
  const delayed = data?.report && data.expected && data.report.through < data.expected;
  return <div className="stack overnight">
    {(error || data?.error || delayed) && <div className="warning row-between wrap" role="status">
      {error || data?.error || "等待最新收盘核对"}<Refresh busy={busy} run={refresh} />
    </div>}
    {data?.report ? <Results report={data.report} /> :
      <div className="panel"><Message text={busy ? "读取隔夜观察数据…" : "暂无可用的同花顺日线归档"} action={refresh} /></div>}
  </div>;
}
