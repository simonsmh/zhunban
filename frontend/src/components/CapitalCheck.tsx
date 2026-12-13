"use client";

import { ChevronDown, Download } from "lucide-react";
import { Segments } from "@/components/Investing";
import { direction, number, percent, type CapitalStudy, type Period } from "@/lib/investing";
import { useView } from "@/lib/resource";

const portfolios = [["base", "原均衡"], ["cross", "跨市场"]] as const;
const schedules = [["monthly", "每月"], ["quarterly", "每季"]] as const;
const charges = [["standard", "常规"], ["stress", "压力"]] as const;
const periods: Record<Period, string> = {
  validation: "2023年起", full: "全区间", development: "2017–2022年", early: "2014–2016年", since2017: "2017年起",
};

function download(data: CapitalStudy) {
  const rows: (string | number | null)[][] = [[
    "区间", "每边费用", "起始资金", "组合", "调仓", "建仓日", "末日", "扣费年化(%)", "最大回撤(%)", "累计(%)", "2026年内(%)",
    "期末资产(元)", "佣金(元)", "滑点(元)", "成交笔数", "适用最低佣金笔数", "日均现金占比(%)",
    "日均国债占比(%)", "未持有国债天数", "交易日数", "最大成交占比(%)", "最大占比日", "对应基金", "超过1%笔数", "超过5%笔数",
  ]];
  for (const id of Object.keys(periods) as Period[]) {
    const block = data.periods[id];
    for (const [fee, label] of charges) for (const principal of data.principals) {
      for (const [freq, pace] of schedules) for (const [method, name] of portfolios) {
        const r = block[fee][principal][freq][method];
        rows.push([periods[id], label, principal, name, pace, block.start, block.end, r.annual_pct, r.drawdown_pct,
          r.return_pct, r.ytd_pct, r.ending_value, r.commission, r.slippage, r.trades, r.floor_trades, r.cash_pct,
          r.bond_pct, r.no_bonds, block.sessions, r.participation_pct, r.day, r.fund, r.above_one, r.above_five]);
      }
    }
  }
  const csv = new Blob(["\uFEFF" + rows.map(row => row.join(",")).join("\r\n") + "\r\n"], {type: "text/csv;charset=utf-8"});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(csv);
  a.download = "capital-" + data.through + ".csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export default function CapitalCheck({ data, period, cost }: {
  data: CapitalStudy; period: Period; cost: "standard" | "stress";
}) {
  const [principal, select] = useView("capital-size", "200000");
  const [portfolio, change] = useView<typeof portfolios[number][0]>("capital-mix", "cross");
  const group = data.periods[period], book = group[cost][principal];
  const m = book.monthly[portfolio], q = book.quarterly[portfolio];
  const worst = m.participation_pct >= q.participation_pct ? m : q;
  const diff = q.annual_pct - m.annual_pct, drawdown = q.drawdown_pct - m.drawdown_pct;
  const delta = m.commission + m.slippage - q.commission - q.slippage;
  const { criteria, checks, quality } = data;
  const rows: [string, number, number, "return" | "value" | "ratio" | "days" | "turnover"][] = [
    ["扣费年化", m.annual_pct, q.annual_pct, "return"],
    ["最大回撤", m.drawdown_pct, q.drawdown_pct, "return"],
    ["佣金与滑点（元）", m.commission + m.slippage, q.commission + q.slippage, "value"],
    ["成交笔数", m.trades, q.trades, "days"],
    ["最低佣金笔数", m.floor_trades, q.floor_trades, "days"],
    ["日均现金占比", m.cash_pct, q.cash_pct, "ratio"],
    ["日均国债占比", m.bond_pct, q.bond_pct, "ratio"],
    ["未持有国债天数", m.no_bonds, q.no_bonds, "days"],
    ["最大成交占比", m.participation_pct, q.participation_pct, "turnover"],
  ];
  return <details className="methodology execution capital-study" id="capital">
    <summary>本金与调仓频率对收益的影响<ChevronDown /></summary>
    <div className="tools">
      <Segments label="模拟本金" items={data.principals.map(n => [String(n), n / 10000 + " 万"] as const)}
        value={principal} set={select} />
      <Segments label="对照组合" items={portfolios} value={portfolio} set={change} />
      <button type="button" className="text-btn" onClick={() => download(data)}><Download />本金对照 CSV</button>
    </div>
    <p className="execution-period">{group.start} 至 {group.end} · {group.sessions} 个交易日 ·
      {cost === "standard" ? " 常规费用" : " 压力费用"} · 每手 100 份，最低佣金 5 元</p>
    <div className="execution-grid">
      <table className="clean-table numeric" aria-label="本金与调仓频率对照">
        <thead><tr><th>指标</th><th>每月调仓</th><th>每季调仓</th></tr></thead>
        <tbody>{rows.map(([title, a, b, kind]) => <tr key={title}>
          <td>{title}</td>{[a, b].map((v, i) => <td key={i} className={kind === "return" ? direction(v) : ""}>
            {kind === "return" ? percent(v) : kind === "days" ? number(v, 0) : kind === "value" ? number(v) :
              number(v, kind === "turnover" ? 4 : 2) + "%"}</td>)}
        </tr>)}</tbody>
      </table>
      <div>
        <p className="capital-delta" aria-live="polite">本金 {Number(principal) / 10000} 万元，改为季度调仓后，
          费用{delta >= 0 ? "减少" : "增加"} {number(Math.abs(delta))} 元。
          年化{diff >= 0 ? "提高" : "降低"} <b>{number(Math.abs(diff), 3)}</b> 个百分点，
          最大回撤{drawdown >= 0 ? "减轻" : "加深"} <b>{number(Math.abs(drawdown), 3)}</b> 个百分点。</p>
        {m.no_bonds === group.sessions && q.no_bonds === group.sessions
          ? <p className="cross-premium"><strong>两种频率都没有持有国债 ETF</strong>按目标比例分配的资金不足一手，余款留作现金。实际配置与目标有较大差异。</p>
          : <p>国债 ETF 目标占 30%。整手取整、买入次序和价格波动都会造成偏差。日均现金不计应收分红，闲置现金不计息。</p>}
        <p className={worst.above_one ? "cross-premium" : ""}>
          {worst.above_five > 0 ? <strong>流动性限制突出</strong> : worst.above_one > 0 && <strong>留意成交量限制</strong>}
          {worst.day} 的 {worst.fund} 模拟交易占该基金当日成交额的 {number(worst.participation_pct, 4)}%，为区间最高。
          仅凭全天成交额无法确认开盘能否成交。</p>
      </div>
    </div>
    <p>在 2023 年起和全区间，比较 5 档本金、两组配置及两种费用。改为季度调仓后，{criteria.total} 组中有 {criteria.cost} 组降费、
      {criteria.annual} 组年化更高、{criteria.drawdown} 组回撤没有加深。
      同时满足三项的有 {criteria.passed} 组，未达到全部通过的条件。登记后模拟仍按月调仓。</p>
    <p className="footnote">四只基金共 {number(quality.bars, 0)} 条日线，近期与同花顺核对 {quality.recent} 条。
      复核 {checks.books} 条资金路径、{number(checks.trades, 0)} 笔模拟交易，{checks.controls} 组 20 万元月度对照逐笔一致。
      历史比较不保证未来表现。</p>
  </details>;
}
