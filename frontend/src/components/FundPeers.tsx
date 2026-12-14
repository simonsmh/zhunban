"use client";

import { useRef } from "react";
import { ChevronDown } from "lucide-react";
import { Segments } from "@/components/Investing";
import { amount, number, percent, type Etfs, type Fund, type FundProfile } from "@/lib/investing";
import { useView } from "@/lib/resource";
import { isCrossBorder } from "@/lib/fundDirectory";

const sorts = [["fee", "费率低"], ["size", "规模大"], ["volume", "成交多"]] as const;
const fee = (p: FundProfile) => Math.round((p.management + p.custody) * 10000) / 10000;

export default function FundPeers({ board, current, choose }: {
  board: Etfs; current: Fund; choose: (row: Fund) => void;
}) {
  const [sort, set] = useView<typeof sorts[number][0]>("peer-sort", "fee");
  const table = useRef<HTMLDivElement>(null);
  function sortBy(column: typeof sort) {
    set(column);
    const pane = table.current;
    const heading = pane?.querySelector(`th[data-column="${column}"]`);
    if (!pane || !heading) return;
    const edge = heading.getBoundingClientRect().right - pane.getBoundingClientRect().right;
    pane.scrollTo({ top: 0, left: Math.max(0, pane.scrollLeft + edge) });
  }
  const profiles = board.profiles;
  const selected = profiles?.items[current.thscode];
  if (!profiles || !selected || current.retirement) return null;
  const peers = board.items.flatMap(row => {
    const profile = profiles.items[row.thscode];
    if (!profile || row.retirement || row.group !== current.group || profile.target !== selected.target) return [];
    return [{ row, profile, rate: fee(profile) }];
  }).sort((a, b) =>
    (sort === "size" ? b.profile.assets_yi - a.profile.assets_yi : sort === "fee" ? a.rate - b.rate : 0)
    || (b.row.amount ?? -1) - (a.row.amount ?? -1) || a.row.thscode.localeCompare(b.row.thscode));
  const rates = peers.map(x => x.rate);
  const low = Math.min(...rates), high = Math.max(...rates);
  const sameDay = peers.every(p => p.profile.size_date === selected.size_date);
  // The HK directory does not poll NAVs. Do not create a permanently empty gap column.
  const cross = isCrossBorder(current) && current.family !== "港股";
  const dates = new Set(peers.map(({ row }) => board.disclosures?.[row.thscode]?.basis?.day));
  const joint = dates.size === 1 && !dates.has(undefined);
  return <details className="panel fund-peers" id="fund-peers"
    onToggle={event => { if (event.currentTarget.open) event.currentTarget.scrollIntoView({ block: "nearest" }); }}>
    <summary>
      <span>跟踪标的 <b>{selected.target}</b></span>
      <span>管理及托管年费率 <b>{number(fee(selected))}%</b></span>
      <span className="text-btn">{peers.length > 1 ? "同标的比较 · " + peers.length + " 只" : "基金费率与规模"}<ChevronDown /></span>
    </summary>
    <div className="row-between wrap">
      <h3>{high === low ? "两项费率合计 " + number(low) + "%" :
        "两项费率合计 " + number(low) + "% 至 " + number(high) + "%"}</h3>
      {peers.length > 1 && <Segments label="同标的基金排序" items={sorts} value={sort} set={sortBy} />}
    </div>
    <p className="footnote">天天基金资料核对日 {selected.as_of ?? profiles.as_of}
      {sameDay && " · 规模截至 " + selected.size_date} · 成交额为 {board.date} {board.slot} 累计值。
      管理费和托管费已反映在基金净值中。还需考虑买卖价差、跟踪误差和交易费用。
      <span className="peer-scroll-note">左右滚动表格可查看费率明细和来源。</span></p>
    {cross && <p className="footnote peer-basis">
      {joint ? [...dates][0] + " · " : "各基金净值日期不同或缺失，暂不可直接比较。"}
      价差为场内收盘价相对同日单位净值的差异。跨境交易有时差，不能当作实时溢价。</p>}
    <div className="table-scroll" ref={table} tabIndex={0} aria-label="同一跟踪标的的费率和成交额">
      <table className="clean-table numeric compact">
        <thead><tr><th>基金</th>{cross && <th>收盘价差</th>}
          <th data-column="fee" aria-sort={sort === "fee" ? "ascending" : "none"}>两费合计</th>
          <th data-column="volume" aria-sort={sort === "volume" ? "descending" : "none"}>成交额</th>
          <th data-column="size" aria-sort={sort === "size" ? "descending" : "none"}>规模（亿元）</th>
          <th>管理费</th><th>托管费</th><th>资料</th></tr></thead>
        <tbody>{peers.map(({ row, profile, rate }) => {
          const basis = board.disclosures?.[row.thscode]?.basis;
          return <tr key={row.thscode} data-selected={current.thscode === row.thscode}>
          <td><button type="button" className="table-link" aria-current={current.thscode === row.thscode || undefined}
            onClick={() => choose(row)}>
            {row.name}<small>{row.thscode}</small></button></td>
          {cross && <td>{percent(basis?.gap_pct)}{!joint && <small>{basis?.day || "未核实"}</small>}</td>}
          <td>{number(rate)}%</td><td>{amount(row.amount)}</td>
          <td>{number(profile.assets_yi)}{!sameDay && <small>{profile.size_date}</small>}</td>
          <td>{number(profile.management)}%</td><td>{number(profile.custody)}%</td>
          <td><a className="source-link" aria-label={row.name + " 天天基金资料"}
            href={"https://fundf10.eastmoney.com/jbgk_" + row.thscode.slice(0,6) + ".html"}
            target="_blank" rel="noopener noreferrer">来源 ↗</a></td>
          </tr>;
        })}</tbody>
      </table>
    </div>
  </details>;
}
