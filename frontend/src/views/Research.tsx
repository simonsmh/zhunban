"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState, type ReactNode } from "react";
import Link from "@/components/WorkspaceLink";
import ResearchIndex from "@/components/ResearchIndex";
import { LossHelp, YieldHelp } from "@/components/MetricHelp";
import DrawdownChart from "@/components/DrawdownChart";
import Attribution from "@/components/Attribution";
import AllocationStudy from "@/components/AllocationStudy";
import PairedStudy from "@/components/PairedObservation";
import ReplicationStudy from "@/components/Replication";
import DiversificationStudy from "@/components/Diversification";
import EntryMonths from "@/components/EntryMonths";
import { ArrowUp, Bell, Calculator, CalendarCheck2, ChevronDown, Download, Info } from "lucide-react";
import { Heading, Message, Refresh, Segments, SeriesChart } from "@/components/Investing";
import { API_BASE } from "@/lib/api";
import { researchURL } from "@/lib/research";
import { direction, localTime, number, percent, type Period, type PlanSnapshot, type Point, type Report, type Research, type Result, type Rule } from "@/lib/investing";
import { useResource, useView } from "@/lib/resource";

const periods = [["validation", "2023 至今"], ["development", "2017–2022"], ["early", "2014–2016"],
  ["since2017", "2017 至今"], ["full", "全区间"]] as const;
const strategies: Rule[] = ["balanced", "trend", "momentum", "defensive", "hive", "benchmark"];
const explanations: Record<Rule, string> = {
  balanced: "沪深300 ETF 占 40%，黄金 ETF 和国债 ETF 各占 30%，每月恢复目标比例。",
  trend: "六只基金各分配 1/6 仓位。月末总回报指数高于过去 200 日均线时持有，否则对应份额留作现金。",
  momentum: "月末取过去 126 个交易日总回报最高的两只基金，各占 50%。回报不为正时保留该份现金。",
  defensive: "在股债金均衡基础上，沪深300 或黄金低于各自 200 日均线时，将该项配置的一半转入国债。此规则在查看后段数据后加入，仅供探索。",
  hive: "沪深300 或黄金低于 60 日均线，且 10 日累计下跌、考夫曼效率比 ≥ 0.3 时，该项仓位减半并转入国债。沿用 Hive 的趋势指标，按日线计算、月末判断。此项为事后探索。",
  benchmark: "以全部可用资金买入沪深300 ETF（510300），每月用已到账现金按整手追加，全程不卖出。",
};
const displays = [["nav", "净值"], ["drawdown", "回撤"]] as const;

function drawdown(values: Point[]): Point[] {
  let peak = 0;
  return values.map(([day, nav]) => {
    peak = Math.max(peak, nav);
    return [day, 100 * (nav / peak - 1)];
  });
}

function metric(value: number, suffix = "%") {
  return <span className={direction(value)}>{suffix === "%" ? percent(value) : (value > 0 ? "+" : "") + number(value) + suffix}</span>;
}

type Display = (typeof displays)[number][0];
function Chart({ run, benchmark, display, set }: {
  run: Result; benchmark: Result; display: Display; set: (v: Display) => void;
}) {
  const dd = display === "drawdown";
  const line = useMemo(() => dd ? drawdown(run.curve) : run.curve, [dd, run]);
  const comparison = useMemo(() => run === benchmark ? undefined :
    dd ? drawdown(benchmark.curve) : benchmark.curve, [benchmark, run, dd]);
  return <section className="panel chart-panel" tabIndex={-1} id="strategy-chart" aria-label="策略走势">
    <div className="row-between wrap">
      <h2>{run.label}</h2>
      <Segments value={display} set={set} items={displays} label="回测曲线" />
    </div>
    <div className="legend"><span>{run.label}</span>{comparison && <span>{benchmark.label} · 基准</span>}</div>
    {dd ? <DrawdownChart key={run.id + run.start + run.end} stats={run} points={line} comparison={comparison} label={run.label + "每日回撤"}/> :
      <SeriesChart key={run.id + run.start} points={line} comparison={comparison} axis digits={3}
        label={run.label + "每日净值，方向键查看交易日"} />}
    <p className="chart-caption">{explanations[run.id]}</p>
  </section>;
}

function Ledger({ run, report, period }: { run: Result; report: Report; period: Period }) {
  const latest = run.executions.slice(-3).reverse();
  return <section id="ledger" className="panel list-panel">
    <div className="row-between wrap"><h2>最近调仓</h2>
      <a download className="button" href={API_BASE + "/api/research/ledger?period=" + period + "&rule=" + run.id}>
        <Download />全部 {run.trades} 笔 CSV</a></div>
    <div className="table-scroll"><table className="clean-table numeric">
      <thead><tr><th>成交日 / 信号日</th><th>基金</th><th>方向</th><th>份额</th><th>开盘价</th><th>含滑点成交价</th><th>佣金</th></tr></thead>
      <tbody>{latest.flatMap(r => r.trades.map(trade => <tr key={r.date + trade.symbol}>
        <td>{r.date}<small>{r.signal}</small></td>
        <td><Link className="fund-link" prefetch={false} href={"/etf?code=" + trade.symbol}>{report.universe[trade.symbol]}</Link><small>{trade.symbol}</small></td>
        <td>{trade.units > 0 ? "买入" : "卖出"}</td><td>{number(Math.abs(trade.units), 0)}</td>
        <td>{number(trade.open,3)}</td><td>{number(trade.fill,6)}</td><td>{number(trade.commission)}</td>
      </tr>))}</tbody>
    </table></div>
    <p className="footnote">本区间佣金共 ¥{number(run.commission)}，滑点成本 ¥{number(run.slippage)}，分红 ¥{number(run.dividends)}。
      期末资产 ¥{number(run.ending_value)}，其中现金 ¥{number(run.cash)}。以上为历史回放。</p>
  </section>;
}

type TargetProps = {
  report: Report; selected: Rule; choose: (id: Rule) => void;
  fund: string; matches: Rule[]; date?: PlanSnapshot; selectDate: (session: string) => void;
};

function allocation(weight: number) {
  return number(weight * 100, Number.isInteger(weight * 100) ? 0 : 2) + "%";
}

function Targets({ report, selected, choose, fund, matches, date, selectDate }: TargetProps) {
  const plans = report.plans;
  const download = useMemo(() => "data:application/json;charset=utf-8," +
    encodeURIComponent(JSON.stringify(plans, null, 2)), [plans]);
  if (!date || !plans || !report.forward) return fund ?
    <p role="status">暂无已登记的配置，无法核对这只基金的目标占比。</p> : null;
  const evidence = report.openings?.find(r => r.target_hash === date.hash);
  const weights = date.weights[selected];
  const fundName = Object.hasOwn(report.universe, fund) ? report.universe[fund] : "";
  const cash = Math.max(0, 1 - Object.values(weights).reduce((a,b) => a+b,0));
  const pieces = Object.entries(report.universe).map(([symbol, name], i) =>
    ({ symbol, name, weight: weights[symbol] || 0, color: ["#2453cd","#7548a7","#00857a","#c03f65","#b36e09","#54718e"][i] }));
  if (cash > .000001) pieces.push({ symbol: "cash", name: "现金", weight: cash, color: "#94a3b8" });
  const visible = pieces.filter(p => p.weight > 0);
  return <section className="target-book" aria-label="开盘前登记的模型配置">
    <div className="row-between wrap">
      <h3>{date.session} 模拟目标<span className="tag neutral">
        {date.session <= report.forward.through ? "收盘已核算" : "等待收盘核对"}</span></h3>
      <div className="tools">
        {plans.length > 1 && <select aria-label="查看过往登记" value={date.session} onChange={e => selectDate(e.target.value)}>
          {plans.slice().reverse().map(p => <option key={p.session} value={p.session}>{p.session}</option>)}
        </select>}
        <select aria-label="跟踪策略" aria-describedby={fund ? "target-fund" : undefined}
          value={selected} onChange={e => choose(e.target.value as Rule)}>
          {strategies.map(r => <option key={r} value={r}>{report.periods.full.runs[r].label}
            {r === "defensive" || r === "hive" ? "（探索）" : ""}
            {fundName && r === "benchmark" ? "（基准）" : ""}
            {fundName && (matches.includes(r) ? " · " + allocation(date.weights[r][fund]) : " · 未配置")}</option>)}
        </select>
      </div>
    </div>
    {fund && <div id="target-fund" className="target-fund" role="status">
      {fundName ? <>
        <strong>{fundName} <small>{fund}</small></strong>
        {!matches.length ? "本次登记的所有方案均未配置" :
          matches.includes(selected) ? "当前目标占比 " + allocation(weights[fund]) : "当前方案未配置"}
        {matches.length > 1 && <span>共 {matches.length} 个方案有配置</span>}
        {matches.length === 1 && matches[0] !== selected && <span>
          {report.periods.full.runs[matches[0]].label} · {allocation(date.weights[matches[0]][fund])}
        </span>}
      </> : (fund === "unknown" ? "这只基金" : fund) + " 不在当前年化模型的研究范围内。"}
    </div>}
    <div aria-hidden className="target-bar">{visible.map(p => <i key={p.symbol} style={{width: p.weight * 100 + "%",background:p.color}} />)}</div>
    <ul className="target-legend" aria-live="polite">{visible.map(p => <li key={p.symbol}>
      <i style={{background:p.color}} />
      {p.symbol === "cash" ? p.name :
        <Link className="fund-link" prefetch={false} href={"/etf?code=" + p.symbol}>{p.name}</Link>} <b>{allocation(p.weight)}</b>
    </li>)}</ul>
    <div className="row-between wrap">
      <p className="footnote">用 {date.signal} 收盘数据计算，{localTime(date.recorded_at,true)} 留档。只表示模型比例，实际模拟仓位还受开盘价、整手和费用影响。</p>
      <Link className="text-btn" href="/etf?group=research">查看全部研究标的</Link>
      <a className="text-btn" href={download} download={"model-targets-" + plans.at(-1)!.session + ".json"}>
        <Download />登记记录 JSON</a>
    </div>
    {evidence ? <details className="opening-check" key={evidence.hash}>
      <summary>{localTime(evidence.observed_at)} 核对开盘价 · {Object.keys(evidence.quotes).length} 只 ETF 双源一致</summary>
      <div className="table-scroll"><table className="clean-table numeric">
        <thead><tr><th>研究标的</th><th>同花顺扶摇</th><th>腾讯</th></tr></thead>
        <tbody>{Object.entries(evidence.quotes).map(([symbol, q]) =>
          <tr key={symbol}><td><Link className="fund-link" href={"/etf?code=" + symbol} prefetch={false}>{report.universe[symbol]}</Link>
            <small>{symbol}</small></td>
            <td>{number(q.fuyao,3)}<small>{localTime(q.fuyao_at)}</small></td>
            <td>{number(q.tencent,3)}<small>{localTime(q.tencent_at)}</small></td>
          </tr>)}</tbody>
      </table></div>
      <div className="row-between wrap">
        <p className="footnote">价格下方显示行情快照时间。这里只核对开盘价，模拟调仓和净值以收盘后核算为准。</p>
        <a className="text-btn" download={"opening-" + evidence.session + ".json"}
          href={"data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify(evidence, null, 2))}>
          <Download />开盘核验 JSON</a>
      </div>
    </details> : <p className="footnote">{date.session <= report.forward.through ?
      "该日未留存盘中开盘价核验记录。" : "盘中将核对同花顺与腾讯的开盘价，六只 ETF 均一致后留档。"}</p>}
  </section>;
}

function FollowUp(props: TargetProps) {
  const { report, selected, fund } = props;
  const track = report.forward;
  useEffect(() => {
    if (!track && fund && location.hash.endsWith("#forward")) document.getElementById("forward")?.scrollIntoView();
  }, [track, fund]);
  if (!track) return report.forward_warning || fund ? <div id="forward" className="warning" role="status">
    {report.forward_warning || "暂无登记记录，无法核对这只基金的目标占比。"}
  </div> : null;
  const current = track.runs[selected];
  return <section id="forward" className="panel list-panel forward">
    <div className="row-between wrap">
      <h2><CalendarCheck2 />登记后跟踪</h2>
      <span className="muted">{track.registered_at.slice(0,10)} 登记 · 已观察 {track.sessions} 个交易日</span>
    </div>
    {report.forward_warning && <div className="warning" role="status">{report.forward_warning}</div>}
    <p>{!current ? "从 " + track.not_before + " 起，等待首个有效交易日收盘。" :
      current.start + " 至 " + current.end + "，使用登记时的规则逐日核算。"}
      每条策略和基准各从 {number(report.capital/10000,0)} 万元现金开始，按实际行情模拟交易。满一年后才显示年化。</p>
    <Targets {...props} />
    {current && <>
      <div className="table-scroll"><table className="clean-table numeric">
        <thead><tr><th>策略</th><th>累计收益</th><th>扣费年化</th><th>最大回撤</th><th>期末资产（元）</th><th>调仓流水</th></tr></thead>
        <tbody>{strategies.map(rule => {
          const r = track.runs[rule];
          if (!r) return null;
          return <tr key={rule} data-selected={rule === selected}>
            <td>{r.label}</td><td>{metric(r.return_pct)}</td>
            <td>{r.annual_pct == null ? "—" : metric(r.annual_pct)}</td><td>{metric(r.drawdown_pct)}</td>
            <td>{number(r.ending_value)}</td><td><a className="text-btn" download
              href={API_BASE + "/api/research/ledger?period=forward&rule=" + rule}>{r.trades} 笔 CSV<Download /></a></td>
          </tr>;
        })}</tbody>
      </table></div>
    </>}
    <div className="tools"><Link className="text-btn" href="/alerts"><Bell />订阅年化跟踪提醒</Link>
      {report.paired && <a className="text-btn" href="#paired">跨市场登记后观察<ChevronDown /></a>}</div>
    <p className="footnote">独立于历史回测，按收盘数据回放。仅在开盘日 09:15 前记录首日和月初目标，错过后不补写目标时间。行情、分红折算、目标或规则有变时暂停追加。无实盘下单。</p>
  </section>;
}

function StrategyTable({ runs, rule, choose }: { runs: Record<Rule, Result>; rule: Rule; choose: (id: Rule) => void }) {
  const [group, setGroup] = useState("main");
  const columns = [
    {group:"main", title:"扣费年化", cell:(r:Result)=>metric(r.annual_pct)},
    {group:"main", title:"最大回撤", cell:(r:Result)=>metric(r.drawdown_pct)},
    {group:"risk", title:"年化波动", cell:(r:Result)=>number(r.volatility_pct)+"%"},
    {group:"risk", title:"夏普", cell:(r:Result)=>number(r.sharpe)},
    {group:"assets", title:"成交笔数", cell:(r:Result)=>r.trades},
    {group:"assets", title:"期末资产（元）", cell:(r:Result)=>number(r.ending_value)},
  ];
  return <section id="comparison" className="panel list-panel">
    <div className="row-between wrap">
      <h2>同区间对照</h2>
      <select value={group} aria-label="策略对照指标" onChange={e=>setGroup(e.target.value)}>
        <option value="main">收益和回撤</option>
        <option value="risk">波动和夏普</option>
        <option value="assets">成交和资产</option>
      </select>
      <span className="muted">点选策略，查看下方的回撤和收益来源</span>
    </div>
    <div className="table-scroll">
      <table className="clean-table numeric" aria-label="同区间策略对照">
        <thead><tr><th scope="col">策略</th>
          {columns.map(c=><th scope="col" key={c.title} data-extra={group!==c.group}>{c.title}</th>)}
        </tr></thead>
        <tbody>{strategies.map(key => {
          const r = runs[key];
          return <tr key={key} data-selected={rule===key} onClick={()=>choose(key)}>
            <td><button type="button" aria-pressed={rule===key} className="table-link">
              {r.label}
              {(key === "defensive" || key === "hive") && <span className="tag neutral">探索</span>}
              {key === "benchmark" && <span className="tag neutral">基准</span>}
            </button></td>
            {columns.map(c=><td key={c.title} data-extra={group!==c.group}>{c.cell(r)}</td>)}
          </tr>;
        })}</tbody>
      </table>
    </div>
    <div className="strategy-choice row-between wrap">
      <span aria-live="polite">已选 {runs[rule].label}</span>
      <button type="button" className="text-btn" onClick={()=>{
        const chart=document.getElementById("strategy-chart");
        chart?.focus({preventScroll:true});
        chart?.scrollIntoView({block:"start"});
      }}>查看走势<ArrowUp/></button>
    </div>
  </section>;
}

function Results({ report, fund }: { report: Report; fund: string }) {
  const [display, changeChart] = useView<Display>("research-chart", "nav");
  function showDrawdown() {
    changeChart("drawdown");
    requestAnimationFrame(() => {
      const chart = document.getElementById("strategy-chart");
      chart?.focus({ preventScroll:true });
      chart?.scrollIntoView({ block:"start" });
    });
  }
  const [period, setPeriod] = useView<Period>("research-period", "validation");
  const [saved, save] = useView<Rule>("research-rule", "balanced");
  const [manual, setManual] = useView<Rule | null>("research-fund-rule:" + fund, null);
  const [chosenDate, selectDate] = useView("research-target-date:" + fund, "");
  const date = report.plans?.find(p => p.session === chosenDate) || report.plans?.at(-1);
  const inModel = Object.hasOwn(report.universe, fund);
  const matches = date && report.forward && inModel
    ? strategies.filter(id => date.weights[id][fund] > 0) : [];
  // Keep a fund-specific choice across Back without overwriting the general
  // research view. The chart, comparison, and targets always use the same rule.
  const rule = manual ?? (matches.length && !matches.includes(saved) ? matches[0] : saved);
  const setRule = inModel ? setManual : save;
  const data = report.periods[period];
  const runs = data.runs;
  const run = runs[rule], base = runs.benchmark;
  const years = Object.keys(run.yearly).reverse();
  const latestYear = years[0];
  const firstYear = years.at(-1);
  const ongoing = period !== "development" && period !== "early";
  const partialFirst = run.start.slice(5, 7) !== "01";
  return <>
    <div className="tools report-controls">
      <Segments items={periods} value={period} set={setPeriod} label="研究区间" />
      <select aria-label="研究策略" value={rule} onChange={e => setRule(e.target.value as Rule)}>
        {strategies.map(s => <option key={s} value={s}>{runs[s].label}{s === "defensive" || s === "hive" ? "（探索）" : ""}</option>)}
      </select>
      <span className="muted">{run.start} 至 {run.end} · {run.sessions} 个交易日</span>
    </div>
    <section className="panel strip performance">
      <div><YieldHelp stats={run}/><b>{metric(run.annual_pct)}</b><small>基准 {percent(base.annual_pct)}</small></div>
      <div><LossHelp stats={run} inspect={showDrawdown}/><b>{metric(run.drawdown_pct)}</b><small>基准 {percent(base.drawdown_pct)}</small></div>
      <div><span>累计收益</span><b>{metric(run.return_pct)}</b><small>初始 {number(report.capital/10000,0)} 万元</small></div>
      <div><span>{latestYear} 年{ongoing && "至今"}</span><b>{metric(run.yearly[latestYear])}</b>
        <small>基准 {percent(base.yearly[latestYear])}</small></div>
    </section>
    <div className="overview-grid research-grid">
      <Chart run={run} benchmark={base} display={display} set={changeChart} />
      <section className="panel analysis-panel">
        <h2>风险与成本</h2>
        <dl className="stat-list">
          <div><dt>年化波动率</dt><dd>{number(run.volatility_pct)}%</dd></div>
          <div><dt>夏普比率（无风险利率为零）</dt><dd>{number(run.sharpe)}</dd></div>
          <div><dt>单边费用升至 15 bp 后年化</dt><dd>{metric(run.stress_annual_pct)}</dd></div>
          {rule !== "benchmark" && <>
            <div><dt>滚动一年跑赢基准</dt><dd>{run.rolling_wins} / {run.rolling_count} 次</dd></div>
            <div><dt>最差一年超额</dt><dd>{metric(run.rolling_worst_pct," 个百分点")}</dd></div>
          </>}
          {rule === "balanced" && <div><dt>黄金换成国债后年化</dt><dd>{metric(data.no_gold_annual_pct)}</dd></div>}
        </dl>
        <p className="footnote">按月末及区间末收盘回看一年，窗口彼此重叠。费用压力情景计入单边 5 bp 佣金和 10 bp 滑点。</p>
      </section>
    </div>
    <StrategyTable runs={runs} rule={rule} choose={setRule}/>
    <section className="panel recovery">
      <div><h2>最大回撤区间</h2>
        <p>{run.drawdown_peak} 至 {run.drawdown_bottom}</p></div>
      <div><h2>重返前高</h2><p>{run.recovered || "区间结束时仍未收复"}</p></div>
      <div><h2>期末回撤</h2><p>{metric(run.current_drawdown_pct)}<small>距最近高点 {run.underwater_days} 天</small></p></div>
    </section>
    <Attribution run={run} report={report} />
    <FollowUp report={report} selected={rule} choose={setRule} fund={fund} matches={matches}
      date={date} selectDate={selectDate} />
    <PairedStudy report={report} />
    <EntryMonths report={report} period={period} run={run} />
    {report.diversification && <DiversificationStudy study={report.diversification} />}
    {report.diversification?.replication && <ReplicationStudy study={report.diversification.replication} />}
    {report.allocation && <AllocationStudy study={report.allocation} />}
    <div id="years" className="split-panels">
      <section className="panel list-panel">
        <h2>逐年收益</h2>
        <div className="table-scroll"><table className="clean-table numeric compact">
          <thead><tr><th>年份</th><th>{run.label}</th><th>沪深300持有</th><th>差值（百分点）</th></tr></thead>
          <tbody>{years.map(y => <tr key={y}><td>{y}{((y === latestYear && ongoing) || (y === firstYear && partialFirst)) && "*"}</td>
            <td>{metric(run.yearly[y])}</td><td>{metric(base.yearly[y])}</td><td>{number(run.yearly[y]-base.yearly[y])}</td></tr>)}</tbody>
        </table></div>
        {(ongoing || partialFirst) && <p className="footnote">* 统计自 {run.start} 至 {run.end}，首尾不足整年时仅列当期收益。</p>}
      </section>
      <section className="panel list-panel">
        <h2>动量参数敏感性</h2>
        <div className="table-scroll"><table className="clean-table numeric compact">
          <thead><tr><th>回看天数</th><th>单边成本</th><th>年化</th><th>最大回撤</th></tr></thead>
          <tbody>{data.stress.map(s => <tr key={s.lookback + "/" + s.cost_bp}>
            <td>{s.lookback} 日</td><td>{s.cost_bp} bp</td><td>{metric(s.annual_pct)}</td><td>{metric(s.drawdown_pct)}</td>
          </tr>)}</tbody>
        </table></div>
        <p className="footnote">仅改变双 ETF 动量的回看期或费用。不同参数的结果可能大幅分化，事后最优参数不能代表未来表现。</p>
      </section>
    </div>
    <Ledger run={run} report={report} period={period} />
    <details id="method" className="panel methodology">
      <summary><Info />数据、假设与局限<ChevronDown /></summary>
      <p>按固定标的回看历史。每段以 ¥{number(report.capital,0)} 单独起步，区间首日前一交易日收盘净值为 1。用上一交易日收盘数据确定每月目标，下个交易日开盘先卖后买。每手 100 份，不做空、不融资，现金不计息。单边佣金 2.5 bp、最低 5 元，滑点 2.5 bp，1 bp 为 0.01%。假设开盘能成交，未模拟排队与额外市场冲击。</p>
      <p>开盘、收盘采用不复权价格，优先取自东方财富，分红拆分来自天天基金。含预热期共核对 {report.dividend_count} 次分红、{report.split_count} 次折算。除息日确认应收款，到账后才可使用。最近交易日与同花顺扶摇核验了 {report.checked.length} 只收盘价和 {report.checked_open.length} 只开盘价。</p>
      {report.sina_days && <p>部分新交易日使用新浪不复权日线，逐日与同花顺扶摇开收盘核对。补录明细为
        {Object.entries(report.sina_days).map(([code,days])=>code+"（"+days.join("、")+"）").join("，")}。</p>}
      <p>{Object.entries(report.universe).map(([code,name]) => name + " " + code).join("、")}。</p>
      <p>全区间自 2014-09-01 开始，使用 2013-08 起的行情预热。2014–2016 年作为补充历史压力区间，2017–2022 年为开发区间。2023 年后数据已用于研究，无法替代登记后的观察。</p>
      {report.actions?.splits.map(e => <p key={e.date}>{e.date}，{e.symbol} 每份变为 {e.ratio} 份，零碎份额{e.rounding === "ceil" ? "向上取整" : "舍去"}。<a className="source-link" href={e.url} target="_blank" rel="noopener noreferrer">{e.source} ↗</a></p>)}
      {report.actions?.suspensions.map(e => <p key={e.symbol}>{e.symbol} 于 {e.dates.join("、")} 停牌，仅沿用前收估值。<a className="source-link" href={e.url} target="_blank" rel="noopener noreferrer">{e.source} ↗</a></p>)}
      <p>年化按实际自然日复合计算，波动率及夏普使用每日收益和 252 个交易日。所有区间均为历史研究，样本选择和事后观察存在偏差。策略间的超额也受资产类别差异影响。</p>
      <p>Hive 趋势防守使用 10 个交易日首尾总回报指数的变化绝对值，除以 10 次每日变化绝对值之和。效率比越高，走势越接近单向。均衡加趋势过滤和 Hive 趋势防守均在查看后段数据后加入。</p>
      {report.forward && <p>跟踪起点参考 {report.forward.base_date} 收盘，登记于 {localTime(report.forward.registered_at,true)}。规则摘要 <code>{report.forward.definition}</code>。登记数据摘要 <code>{report.forward.base_hash}</code>。</p>}
      {report.prior_registration && <p>旧版于 {localTime(report.prior_registration.registered_at, true)} 登记，已有 {report.prior_registration.sessions} 个观察日。补充早期行情并按公告核定拆分比例和取整方法后另行登记，保留原登记。原规则摘要 <code>{report.prior_registration.definition}</code>。</p>}
      <p>数据提取于北京时间 {localTime(report.fetched_at,true)} · SHA-256 <code>{report.hash}</code></p>
    </details>
  </>;
}

type ResearchProps = { balance?: { entry: ReactNode; open: () => void } };

export default function ResearchPage(props: ResearchProps) {
  return <Suspense fallback={<Message text="读取年化研究…" />}><ResearchScreen {...props} /></Suspense>;
}

function ResearchScreen({ balance }: ResearchProps) {
  const query = (useSearchParams().get("fund") || "").normalize("NFKC").trim().toUpperCase();
  const requested = query && !/^\d{6}(?:\.(SH|SZ))?$/.test(query) ? "unknown" : query;
  const { data, error, refresh, busy } = useResource<Research>(researchURL, 600000);
  const report = data?.report;
  const fund = report && requested.length === 6
    ? Object.keys(report.universe).find(code => code.slice(0, 6) === requested) || requested : requested;
  const available = Boolean(report);
  // Repair a missed startup event without polling the full report once it is ready.
  useEffect(() => {
    if (available || data?.error) return;
    const retry = () => { if (!document.hidden) void refresh(); };
    const timer = window.setInterval(retry, 10000);
    return () => window.clearInterval(timer);
  }, [available, data?.error, refresh]);
  const behind = report && data?.expected_date && report.as_of < data.expected_date;
  return <div className="stack research" id="research-start">
    <Heading title="年化研究" subtitle={report ? <>回测至 <time>{report.as_of}</time></> : "同步历史数据"}>
      <div className="tools study-tools">
        <Link href="/lab" className="button"><Calculator/>组合回测</Link>
        <Refresh run={refresh} busy={busy} />
      </div>
    </Heading>
    {balance?.entry}
    {report && <ResearchIndex key={fund} report={report} openBalance={balance?.open}/>}
    {(error || data?.error || behind) && <div className="warning" role="status">
      {error || data?.error || "等待最新交易日核验"}{report && "，保留上次结果"}
    </div>}
    {report ? <Results key={fund} report={report} fund={fund} /> : <section className="panel">
      <Message text={error || data?.error || "正在核验日线、分红和折算，请稍候…"} action={refresh} />
    </section>}
  </div>;
}
