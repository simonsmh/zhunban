"use client";

import { ChevronDown, Download } from "lucide-react";
import Link from "@/components/WorkspaceLink";
import { direction, localTime, number, percent, type PairedObservation, type Report } from "@/lib/investing";

function save(data: PairedObservation) {
  const file = new Blob([JSON.stringify(data, null, 2) + "\n"], {type: "application/json;charset=utf-8"});
  const link = document.createElement("a");
  const name = data.openings.at(-1)?.session ?? data.plan.first;
  link.href = URL.createObjectURL(file);
  link.download = "paired-" + name + "-through-" + data.through + ".json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

const labels: Record<string, string> = {
  "510300.SH": "沪深300", "513500.SH": "标普500", "518880.SH": "黄金", "511010.SH": "国债",
};

export default function PairedStudy({ report }: { report: Report }) {
  const state = report.paired;
  if (!state) return report.paired_warning ? <p role="status" className="warning">{report.paired_warning}</p> : null;
  const { plan, sessions, through, openings, misses, runs } = state;
  const latest = report.plans?.at(-1)?.session;
  const day = latest && latest >= plan.first ? latest : plan.first;
  const evidence = openings.find(o => o.session === day);
  const quote = evidence?.quotes[plan.fund];
  const lost = Object.keys(misses).sort();
  const drift = report.paired_warning || (through < report.as_of && "跨市场收盘核验尚未完成，保留上次记录");
  const change = runs.base && runs.cross ? runs.cross.return_pct - runs.base.return_pct : null;
  return <section className="panel list-panel paired" id="paired" aria-label="跨市场登记后观察">
    <div className="row-between wrap">
      <h2>跨市场登记后观察 <span className="tag neutral">独立模拟</span></h2>
      <button className="text-btn" type="button" onClick={() => save(state)}><Download />登记与记录 JSON</button>
    </div>
    {drift && <div className="warning" role="status">{drift}</div>}
    <p className="muted">登记于 {plan.registered_at.slice(0, 10)} {plan.registered_at.slice(11,19)} · 首个观察日 {plan.first} ·
      {sessions ? "已核实 " + sessions + " 个收盘日" : "尚无收盘记录"}</p>
    <div className="paired-layout">
      <div>
        <h3>两组各从 {number(plan.capital / 10000,0)} 万元开始</h3>
        <table className="clean-table numeric" aria-label="跨市场登记权重">
          <thead><tr><th>基金</th><th>原均衡</th><th>跨市场</th></tr></thead>
          <tbody>{plan.order.map(s => <tr key={s}>
            <td><Link className="fund-link" prefetch={false} href={"/etf?code=" + s + (s === plan.fund ? "#disclosure" : "")}>{labels[s]}</Link></td>
            <td>{100 * (plan.base[s] || 0)}%</td><td>{100 * plan.cross[s]}%</td>
          </tr>)}</tbody>
        </table>
      </div>
      <div>
        <h3>{day} · 513500 开盘核验</h3>
        {quote && evidence ? <div className="paired-evidence" role="status">
          <strong>同花顺与腾讯开盘价均为 {number(quote.fuyao,3)} 元</strong>
          <p>于 {localTime(evidence.observed_at)} 核对。开盘记录只验证价格，实际成交量和排队情况未知。</p>
        </div> : misses[day] ? <div role="status" className="cross-premium">
          <strong>开盘未核实，本轮跳过 513500 调仓</strong>
          保留原持仓或现金。可能因延迟复牌、数据滞后或服务离线，具体情况请核对原始公告。
        </div> : <p>等待 {plan.window[0]} 开始核对同花顺与腾讯行情。若 {plan.window[1]} 前仍未核实开盘价，本轮跳过标普 ETF 调仓，保留原份额或现金。</p>}
        <p className="footnote">首日及每月初按前收计算目标。两组均计佣金、最低收费和滑点，收盘后核算收益，满 365 个自然日才显示年化。</p>
        <div className="tools">
          <Link className="text-btn" href="/etf?code=513500.SH#disclosure" prefetch={false}>净值与风险公告</Link>
          {report.diversification && <a className="text-btn" href="#diversification">历史对照<ChevronDown /></a>}
        </div>
      </div>
    </div>
    {runs.base && runs.cross && change !== null && <>
      <p>{through} 收盘 · 跨市场累计收益比原均衡{change >= 0 ? "高" : "低"} {number(Math.abs(change))} 个百分点</p>
      <div className="table-scroll"><table className="clean-table numeric" aria-label="跨市场登记后收益">
        <thead><tr><th>组合</th><th>累计收益</th><th>最大回撤</th><th>年化</th><th>期末资产（元）</th></tr></thead>
        <tbody>{[runs.base,runs.cross].map((row, i) => <tr key={i}><td>{i ? "跨市场" : "原均衡"}</td>
          <td className={direction(row.return_pct)}>{percent(row.return_pct)}</td><td>{percent(row.drawdown_pct)}</td>
          <td>{row.annual_pct == null ? "—" : percent(row.annual_pct)}</td><td>{number(row.ending_value)}</td>
        </tr>)}</tbody>
      </table></div>
    </>}
    <details className="methodology">
      <summary>开盘核实 {openings.length} 次 · 未核实 {lost.length} 次<ChevronDown /></summary>
      {lost.length > 0 && <p>缺少开盘证据的调仓日为 {lost.join("、")}，会改变跨市场的实际模拟仓位。</p>}
      <p>登记基准日 {plan.signal}，513500 不复权收盘价 {number(plan.close,3)} 元。盘中仅留存调仓日指定时段内同日有成交、
        不超过 120 秒且开盘价吻合的双源记录。收盘另核对日线。时差、场内溢价和汇率均影响表现。全程没有向券商发送订单。</p>
      <p>513500 收盘核对采用同花顺与{state.tencent_days?.length === sessions + 1 ? "腾讯" : "东方财富"}的价格和成交额。
        {!!state.tencent_days?.length && state.tencent_days.length !== sessions + 1 &&
          "其中 " + state.tencent_days.length + " 日以腾讯替代东方财富，日期见导出记录。"}</p>
      <p>登记 SHA-256 <code>{plan.hash}</code>。原六模型目标 SHA-256 <code>{plan.target_hash}</code>。</p>
    </details>
  </section>;
}
