"use client";

import Link from "@/components/WorkspaceLink";
import { useMemo } from "react";
import { ChevronDown, Download } from "lucide-react";
import CrossSources from "@/components/CrossSources";
import CapitalCheck from "@/components/CapitalCheck";
import ExecutionCheck from "@/components/ExecutionCheck";
import { Segments } from "@/components/Investing";
import { direction, number, percent, type Diversification, type Period } from "@/lib/investing";
import { useView } from "@/lib/resource";

const intervals = [
  ["validation", "2023 年起"], ["development", "2017–2022 年"], ["early", "2014–2016 年"],
  ["since2017", "2017 年起"], ["full", "全区间"],
] as const;
const scenarios = [["standard", "常规费用"], ["stress", "压力费用"]] as const;
const variants = [["base", "原均衡"], ["cross", "跨市场"]] as const;

function csv(data: Diversification) {
  const rows: (string | number | null)[][] = [[
    "开始日", "截止日", "费用", "组合", "年化(%)", "最大回撤(%)", "累计收益(%)", "期末资产(元)",
    "佣金(元)", "滑点(元)", "交易笔数", "2026年内(%)", "513500最大成交占比(%)", "最大占比日", "停牌未调份额",
  ]];
  for (const [id] of intervals) {
    const block = data.periods[id];
    for (const [cost, name] of scenarios) for (const [side, label] of variants) {
      const run = block[cost][side];
      rows.push([block.start, block.end, name, label, run.annual_pct, run.drawdown_pct, run.return_pct, run.ending_value,
        run.commission, run.slippage, run.trades, run.ytd_pct, run.max_participation_pct, run.max_participation_day,
        run.blocked_units]);
    }
  }
  return "data:text/csv;charset=utf-8," + encodeURIComponent("\uFEFF" + rows.map(r => r.join(",")).join("\r\n") + "\r\n");
}

export default function DiversificationStudy({ study }: { study: Diversification }) {
  const [period, select] = useView<Period>("cross-period", "validation");
  const [scenario, change] = useView<typeof scenarios[number][0]>("cross-cost", "standard");
  const link = useMemo(() => csv(study), [study]);
  const block = study.periods[period];
  const { base, cross } = block[scenario];
  const { basis, quality, checks } = study;
  const extra = cross.annual_pct - base.annual_pct;
  const risk = cross.drawdown_pct - base.drawdown_pct;
  const metrics: [string, number, number][] = [
    ["扣费年化", base.annual_pct, cross.annual_pct],
    ["最大回撤", base.drawdown_pct, cross.drawdown_pct],
    ["累计收益", base.return_pct, cross.return_pct],
  ];
  if (base.ytd_pct != null && cross.ytd_pct != null) metrics.push(["2026 年内", base.ytd_pct, cross.ytd_pct]);
  return <section id="diversification" className="panel list-panel diversification">
    <div className="row-between wrap">
      <h2>跨市场分散 <span className="tag neutral">独立探索</span></h2>
      <div className="tools">
        <select value={period} onChange={e => select(e.target.value as Period)} aria-label="跨市场研究区间">
          {intervals.map(([key, label]) => <option value={key} key={key}>{label}</option>)}
        </select>
        <Segments items={scenarios} value={scenario} set={change} label="跨市场费用" />
        <a className="text-btn" href={link} download={"diversification-" + study.through + ".csv"}><Download />对照 CSV</a>
      </div>
    </div>
    <p className="footnote">把 40% 的沪深300 仓位分成沪深300、标普500（513500）各 20%，黄金与国债仍各占 30%。
      每月再平衡，独立于六个登记模型。研究固定截至 {study.through}。</p>
    <div className="cross-grid">
      <div>
        <div className="row-between wrap">
          <h3>{block.start} 至 {block.end}</h3><span className="muted">{block.sessions} 个交易日</span>
        </div>
        <table className="clean-table numeric" aria-label="跨市场与均衡对照">
          <thead><tr><th>指标</th><th>原均衡</th><th>跨市场</th></tr></thead>
          <tbody>{metrics.map(([name, a, b], i) => <tr key={name} data-selected={!i}>
            <td>{name}</td><td className={direction(a)}>{percent(a)}</td><td className={direction(b)}>{percent(b)}</td>
          </tr>)}
          <tr><td>费用（元）</td><td>{number(base.commission + base.slippage)}</td><td>{number(cross.commission + cross.slippage)}</td></tr>
        </tbody></table>
        <p className="cross-delta" aria-live="polite">年化{extra >= 0 ? "提高" : "降低"} <b>{number(Math.abs(extra))}</b> 个百分点，
          最大回撤{risk >= 0 ? "减轻" : "加深"} <b>{number(Math.abs(risk))}</b> 个百分点。</p>
      </div>
      <div>
        <h3>开盘成交与溢价风险</h3>
        <p>{cross.max_participation_day} 模拟交易金额占 513500 当天成交额的 {number(cross.max_participation_pct,3)}%，
          为所选区间最高值。无法确认开盘时有足够成交量。
          {cross.blocked_units !== 0 && <>{quality.skip} 停牌至 10:30，跳过 {number(Math.abs(cross.blocked_units),0)} 份调仓。</>}</p>
        <div className="cross-premium">
          <strong>收盘价与单位净值相差 {percent(basis.gap_pct)}</strong>
          <p>{basis.latest} 场内收盘价 {number(basis.close,3)} 元，同日单位净值 {number(basis.unit_value,4)} 元。
            两者估值时点不同，价差仅供事后核对，不能当作实时溢价或交易信号。</p>
        </div>
        <Link className="text-btn" prefetch={false} href="/etf?code=513500.SH#disclosure">查看标普500 ETF 行情与近期公告 →</Link>
        <div className="tools">
          <a className="source-link" href="https://pdf.dfcfw.com/pdf/H2_AN202611301832220222_1.pdf" target="_blank" rel="noopener noreferrer">12 月 1 日停复牌公告 ↗</a>
          <a className="source-link" href="https://pdf.dfcfw.com/pdf/H2_AN202612111832616597_1.pdf" target="_blank" rel="noopener noreferrer">12 月 11 日溢价提示 ↗</a>
        </div>
      </div>
    </div>
    <CrossSources study={study} period={period} cost={scenario} select={select} change={change}/>
    {study.capital && <CapitalCheck data={study.capital} period={period} cost={scenario} />}
    {study.execution && <ExecutionCheck data={study.execution} period={period} cost={scenario} />}
    {study.replication && <a href="#replication" className="text-btn">查看四只标普 500 ETF 的复核结果<ChevronDown /></a>}
    <details className="methodology">
      <summary>逐月建仓与数据核对<ChevronDown /></summary>
      <p>以下为常规费用下的补充检查。每月独立从 20 万元开始，统计完整持有期的累计收益，多个窗口互相重叠。亏损指跨市场组合期末资产低于本金。</p>
      <div className="table-scroll"><table className="clean-table numeric compact">
        <thead><tr><th>持有期</th><th>跑赢原均衡</th><th>亏损</th><th>超额中位数</th><th>最差超额</th><th>最差建仓日</th></tr></thead>
        <tbody>{Object.entries(block.entries).map(([months, w]) => <tr key={months}><td>{months} 个月</td>
          <td>{w.wins} / {w.count}</td><td>{w.losses} 次</td><td>{number(w.median_points)} 个百分点</td>
          <td>{number(w.worst_points)} 个百分点</td><td>{w.worst_start}</td></tr>)}</tbody>
      </table></div>
      <p>先固定两组配比与判断条件，再读取新增品种价格。开发期、2023 年起、全区间均要求常规与压力费用下年化更高，
        后两个区间还要求常规费用下最大回撤不加深。{study.passed ? "这些历史条件均满足。" : "未满足全部条件。"}
        早期也有跑输，未做前瞻验证。压力费用按单边佣金 5 bp、滑点 10 bp 计算。</p>
      <p>513500 共有 {quality.bars} 条不复权日线，东方财富、腾讯和新浪有 {quality.different_days.length} 天价格不完全一致。
        最近 {quality.recent} 个交易日与同花顺扶摇核对。共核算 {checks.books} 条资金路径、{number(checks.trades,0)} 笔模拟交易。
        {quality.split} 停牌并完成一拆二，按前收总市值估值。
        <a className="source-link" href="https://pdf.dfcfw.com/pdf/H2_AN202203301555935458_1.pdf" target="_blank" rel="noopener noreferrer">拆分结果公告 ↗</a></p>
      <p>收盘价与天天基金单位净值有 {number(basis.matched,0)} 个日期可配对，其中 {basis.above_10} 天价差至少为 +10%。
        {basis.missing} 天缺少同日净值。{quality.month_starts} 个调仓日中，{quality.monthly_warnings} 天有溢价提示公告。
        交易时差、汇率、申购限制和溢价变化都会影响收益。</p>
      <p>事前方案 SHA-256 <code>{study.protocol}</code>。对照归档 SHA-256 <code>{study.archive_hash}</code>。</p>
    </details>
  </section>;
}
