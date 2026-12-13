"use client";

import { ChevronDown, Download } from "lucide-react";
import { Segments } from "@/components/Investing";
import { direction, number, percent, type ExecutionStudy, type Period } from "@/lib/investing";
import { useView } from "@/lib/resource";

const times = [["open", "开盘成交"], ["close", "收盘成交"]] as const;
const methods = [["base", "原均衡"], ["cross", "跨市场"], ["guard", "警示限买"]] as const;
const costs = [["standard", "常规费用"], ["stress", "压力费用"]] as const;

function download(data: ExecutionStudy) {
  const rows: (string | number | null)[][] = [[
    "开始日", "截止日", "费用", "交易时点", "组合", "年化(%)", "最大回撤(%)", "累计收益(%)", "2026年内(%)",
    "佣金(元)", "滑点(元)", "交易笔数", "期末资产(元)", "期末513500份额", "警示窗口数", "暂停新增次数", "暂停新增份额合计", "开盘停牌日数",
  ]];
  for (const period of Object.values(data.periods)) {
    for (const [fee, charge] of costs) for (const [time, hour] of times) for (const [strategy, name] of methods) {
      const r = period[fee][time][strategy];
      rows.push([period.start, period.end, charge, hour, name, r.annual_pct, r.drawdown_pct, r.return_pct,
        r.ytd_pct, r.commission, r.slippage, r.trades, r.ending_value, r.units, period.warnings, r.skips,
        r.skipped_units, r.halts]);
    }
  }
  const file = new Blob(["\uFEFF" + rows.map(r => r.join(",")).join("\r\n") + "\r\n"], {type:"text/csv;charset=utf-8"});
  const a = document.createElement("a");
  a.download = "execution-" + data.through + ".csv";
  a.href = URL.createObjectURL(file);
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export default function ExecutionCheck({ data, period, cost }: {
  data: ExecutionStudy; period: Period; cost: "standard" | "stress";
}) {
  const [time, select] = useView<typeof times[number][0]>("execution-hour", "close");
  const group = data.periods[period];
  const pair = group[cost];
  const selected = pair[time];
  const criteria = data.criteria;
  const gap = selected.guard.drawdown_pct - selected.cross.drawdown_pct;
  return <details className="methodology execution" id="execution">
    <summary>收盘成交与溢价警示对照<ChevronDown /></summary>
    <div className="row-between tools wrap">
      <Segments items={times} value={time} set={select} label="模拟成交时点" />
      <button type="button" className="text-btn" onClick={() => download(data)}><Download />时点对照 CSV</button>
    </div>
    <p className="execution-period">{group.start} 至 {group.end} · {cost === "standard" ? "常规费用" : "压力费用"}</p>
    <div className="execution-grid">
      <div>
        <div className="table-scroll"><table className="clean-table numeric" aria-label="执行时点与警示限制">
          <thead><tr><th>组合</th><th>年化</th><th>最大回撤</th><th>累计收益</th></tr></thead>
          <tbody>{methods.map(([id, name]) => {
            const r = selected[id];
            return <tr key={id} data-selected={id === "cross"}>
              <td>{name}</td>
              {[r.annual_pct, r.drawdown_pct, r.return_pct].map((v,i) =>
                <td className={direction(v)} key={i}>{percent(v)}</td>)}
            </tr>;
          })}</tbody>
        </table></div>
        <p>跨市场组合按开盘成交的年化为 <b>{percent(pair.open.cross.annual_pct)}</b>，
          延至收盘为 <b>{percent(pair.close.cross.annual_pct)}</b>。两者都按前收决定目标。
          {pair.open.cross.halts > 0 && "2026-12-01 早盘停牌，开盘组跳过这只基金，收盘组按复牌后的收盘价模拟。"}</p>
      </div>
      <div>
        <p aria-live="polite"><b>{group.months} 个调仓日</b>中有 {group.warnings} 次查到溢价警示，
          {selected.guard.skips} 次暂停增持 513500。与同一时点的跨市场组合相比，
          最大回撤{Math.abs(gap) < 0.00005 ? "相同" : (gap > 0 ? "减轻 " : "加深 ") + number(Math.abs(gap),3) + " 个百分点"}。</p>
        <p>限买规则只看调仓前第 6 至第 2 个交易日及期间休市日的提示，为披露预留一个交易日。
          有提示就暂停买入，仍可减持。共核对 {data.notice_days} 天的 {data.notices} 份公告。</p>
      </div>
    </div>
    <p>按两个起点（2014 年 9 月、2023 年 1 月）、两档费用和两个时点比较，
      {criteria.reduced_drawdown === 0 ? criteria.warning_checks + " 组限买都没减轻回撤。" :
        criteria.warning_checks + " 组限买中有 " + criteria.reduced_drawdown + " 组减轻了回撤。"}
      警示用于核对风险，登记模型沿用原规则。</p>
    <p className="footnote">该项在看过历史后进行。按真实场内价格模拟，不保证能在指定时点成交。
      已逐日核算 {data.checks.books} 条路径及 {number(data.checks.trades,0)} 笔模拟交易。方案 SHA-256 <code>{data.protocol}</code>。</p>
  </details>;
}
