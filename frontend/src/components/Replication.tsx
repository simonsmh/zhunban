"use client";

import Link from "@/components/WorkspaceLink";
import { useMemo } from "react";
import { ChevronDown, Download } from "lucide-react";
import { Segments } from "@/components/Investing";
import { direction, number, percent, type Replication } from "@/lib/investing";
import { useView } from "@/lib/resource";

const periods = [["main", "2023 年 1 月起"], ["later", "2023 年 5 月起"]] as const;
const fees = [["standard", "常规费用"], ["stress", "压力费用"]] as const;
const views = [["returns", "收益与回撤"], ["unit", "期末按净值"], ["auction", "开盘成交"]] as const;
const heads = {
  returns: ["扣费年化", "最大回撤", "2026 年内"],
  unit: ["原年化", "重估年化", "估值差额"],
  auction: ["停牌次数", "跳过调仓", "最大占比"],
};

function csv(data: Replication) {
  const rows: Array<Array<string | number | null>> = [[
    "开始", "截至", "费用", "基金", "代码", "扣费年化(%)", "最大回撤(%)", "累计(%)", "2026年内(%)", "佣金(元)",
    "滑点(元)", "交易数", "开盘停牌日数", "跳过调仓次数", "最高占当日成交额(%)", "最高占比日", "估值日",
    "该日收盘估值年化(%)", "该日按单位净值估值年化(%)", "当日持有份额", "估值差额(元)", "占组合(%)",
  ]];
  for (const [key] of periods) {
    const block = data.periods[key];
    for (const [cost, title] of fees) {
      for (const [code, row] of Object.entries(block[cost])) {
        const fund = data.funds[code];
        rows.push([block.start, data.through, title, fund?.name || "原均衡", fund ? code : null,
          row.annual_pct, row.drawdown_pct, row.return_pct, row.ytd_pct, row.commission, row.slippage, row.trades,
          fund?.missed_auctions.filter(d => d >= block.start).length ?? null, fund ? row.blocked.length : null,
          row.max_participation_pct, row.max_participation_day, data.mark, row.mark_annual_pct, row.unit_annual_pct,
          row.mark_units, row.mark_gap, row.mark_gap_pct]);
      }
    }
  }
  return "data:text/csv;charset=utf-8," + encodeURIComponent("\uFEFF" + rows.map(r => r.join(",")).join("\r\n") + "\r\n");
}

export default function ReplicationStudy({ study }: { study: Replication }) {
  const [period, change] = useView<typeof periods[number][0]>("replication-period", "main");
  const [cost, setCost] = useView<typeof fees[number][0]>("replication-cost", "standard");
  const [mode, setView] = useView<typeof views[number][0]>("replication-measure", "returns");
  const href = useMemo(() => csv(study), [study]);
  const block = study.periods[period];
  const data = block[cost];
  const revalue = mode === "unit";
  return <section className="panel list-panel replication" id="replication">
    <div className="row-between wrap">
      <h2>换用同指数基金 <span className="tag neutral">历史复核</span></h2>
      <a className="text-btn" href={href} download={"sp500-comparison-" + study.through + ".csv"}>
        <Download />两组明细 CSV</a>
    </div>
    <p className="footnote">保留跨市场组合的权重和交易规则，只替换其中 20% 的标普 500 ETF。每行显示整个组合的表现。
      {period === "main" ? "国泰、华夏和博时都有完整区间行情。" : "南方于 2023 年 4 月上市，从次月起与博时及原均衡同步比较。"}</p>
    <div className="tools">
      <select aria-label="同指数复核起点" value={period} onChange={e => change(e.target.value as typeof period)}>
        {periods.map(([id, title]) => <option value={id} key={id}>{title}</option>)}
      </select>
      <Segments items={fees} value={cost} set={setCost} label="同指数复核费用" />
      <Segments items={views} value={mode} set={setView} label="同指数复核指标" />
    </div>
    <div className="row-between wrap muted" aria-live="polite">
      <span>{block.start} 至 {revalue ? study.mark : study.through}</span>
      <span>{revalue ? "同日收盘价与单位净值对比" : block.sessions + " 个交易日"}</span>
    </div>
    <div className="table-scroll"><table className="clean-table numeric" aria-label="同指数替换结果">
      <thead><tr><th>组合</th>{heads[mode].map(label => <th key={label}>{label}</th>)}</tr></thead>
      <tbody>{Object.entries(data).map(([code, row]) => {
        const fund = study.funds[code];
        return <tr key={code} data-selected={!fund}>
          <td>{fund ? <Link className="table-link" prefetch={false} href={"/etf?code=" + code + "#disclosure"}>
            {fund.name.replace("标普500ETF", "")}<small>{code}</small></Link> : "原均衡"}</td>
          {mode === "returns" ? <>
            <td className={direction(row.annual_pct)}>{percent(row.annual_pct)}</td>
            <td className={direction(row.drawdown_pct)}>{percent(row.drawdown_pct)}</td>
            <td className={direction(row.ytd_pct)}>{percent(row.ytd_pct)}</td>
          </> : revalue ? <>
            <td>{percent(row.mark_annual_pct)}</td>
            <td>{percent(row.unit_annual_pct)}</td>
            <td>{fund ? percent(row.mark_gap_pct) : "—"}</td>
          </> : <>
            <td>{fund ? fund.missed_auctions.filter(day => day >= block.start).length : "—"}</td>
            <td>{fund ? row.blocked.length : "—"}</td>
            <td>{fund ? number(row.max_participation_pct,3) + "%" : "—"}</td>
          </>}
        </tr>;
      })}</tbody>
    </table></div>
    {mode === "returns" ? <p className="footnote">
      {period === "main" && study.passed && "两只替代基金在两档费用下均比原均衡年化更高、最大回撤更浅。"}
      同一指数的产品高度相关，换基金不能验证其他市场或未来表现。选择基金名称查看净值与公告。</p>
      : revalue ? <p className="cross-premium">估值差额为所持标普 ETF 收盘市值减去同日净值估值，占原组合总资产的比例。
        只改期末估值，保留历史成交。净值公布有时滞，无法据此估算实时溢价或按净值成交。</p>
      : <p className="footnote">只统计月初开盘停牌。无需变动整手时不计为跳过调仓。最大占比为单笔模拟金额占该基金当天成交额的最高值，
        无法证明开盘时有足够的成交量。</p>}
    <details className="methodology">
      <summary>产品范围、停牌与核对依据<ChevronDown /></summary>
      <p>按天天基金目录和跟踪标的纳入沪深交易所标普 500 宽基 ETF。现有目录可能遗漏已退市产品。
        多源日线逐日核对，近期价格和单位净值加核同花顺。南方的较短区间单列，不用于判断全期表现。</p>
      <p>国泰在 2025 年 1 月 10 日及 24 日全天停牌，沿用前收估值。遇到月初开盘停牌，跳过该笔调仓。
        <a className="source-link" href="https://pdf.dfcfw.com/pdf/H2_AN202501121641896558_1.pdf" target="_blank" rel="noopener noreferrer">1 月 13 日复牌公告 ↗</a>
        {" · "}<a className="source-link" href="https://pdf.dfcfw.com/pdf/H2_AN202501231642488172_1.pdf" target="_blank" rel="noopener noreferrer">1 月 24 日停牌公告 ↗</a></p>
      <p>复核方案 SHA-256 <code>{study.protocol}</code>。行情归档 SHA-256 <code>{study.archive_hash}</code>。</p>
    </details>
  </section>;
}
