"use client";

import { useMemo, useState } from "react";
import { ArrowRight, Check, ChevronDown } from "lucide-react";
import { number } from "@/lib/investing";
import { liquidityLevels, replayLab, type LabData, type LabRun } from "@/lib/lab";
import { change } from "./LabEvidence";
import { planName } from "./LabControls";

type Props={
  data:LabData; months:string[]; run:LabRun;
  select:(level:number)=>void; inspect:(date:string)=>void;
};

export function showLiquidity(){
  const panel=document.getElementById("lab-liquidity") as HTMLDetailsElement|null;
  if (!panel) return;
  panel.open=true;
  panel.scrollIntoView({block:"start"});
  panel.querySelector("summary")?.focus({preventScroll:true});
}

function Table({data,months,run,select,inspect}:Props) {
  const p=run.params, active=p.liquidityPct??0;
  const rows=useMemo(()=>liquidityLevels.map(limit=>limit===active ? run :
    replayLab(data,{...p,liquidityPct:limit},months)),[data,months,run,active,p]);
  const first=run.decisions.find(d=>d.limited?.length);
  const order=first?.limited?.[0];
  const annual=run.stats.annual_pct!==null;
  const diff=run.stats.ending_value-rows[0].stats.ending_value;
  return <div className="lab-liquidity">
    <p className="muted">{planName(p)} · 保持配比、资金和调仓条件一致。点选一档，上方方案及对照一起重算。</p>
    <div className="table-scroll">
      <table className="clean-table numeric compact">
        <thead><tr><th>前日限额</th><th>{annual?"扣费年化":"累计收益"}</th><th>最大回撤</th>
          <th>买入受限</th><th>卖出受限</th><th>成交占当日最高</th><th>平均现金占比</th><th>期末资产（元）</th></tr></thead>
        <tbody>{rows.map(({stats:s},i)=>{
          const level=liquidityLevels[i];
          return <tr key={level} data-selected={active===level} onClick={()=>select(level)}>
            <td><button type="button" aria-pressed={active===level}>{level?level+"%":"不限"}{active===level&&<Check/>}</button></td>
            <td>{change(s.annual_pct??s.return_pct)}</td><td>{change(s.drawdown_pct)}</td>
            <td>{level?s.limited_buys+" 笔":"—"}</td><td>{level?s.limited_sells+" 笔":"—"}</td>
            <td>{s.participation_pct===null?"—":number(s.participation_pct)+"%"}</td>
            <td>{number(s.cash_pct)}%</td><td>{number(s.ending_value)}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    {active>0&&<div className="lab-liquidity-note" role="status">
      <strong>与不限相比，期末{Math.abs(diff)<.005?"资产无差异":(diff>0?"多 ":"少 ")+number(Math.abs(diff))+" 元"}</strong>
      <p className="lab-cap-mobile">买入受限 {run.stats.limited_buys} 笔，卖出受限 {run.stats.limited_sells} 笔。
        {run.stats.participation_pct!==null&&"单笔占当日成交额最高 "+number(run.stats.participation_pct)+"%。"}</p>
      {first&&order?<p>首次限量在 {first.date}。{order[0]} 原计划{order[2]>0?"买入":"卖出"} {number(Math.abs(order[2]),0)} 份，
        {order[4]===null?"上一交易日缺少成交额，跳过该笔。":
          "按前日成交额 "+number(order[4])+" 元、前收 "+number(order[5],3)+" 元计算，最多 "+number(order[3],0)+" 份。"}
        <button type="button" className="text-btn" onClick={()=>inspect(first.date)}>查看这次调仓<ArrowRight/></button>
      </p>:<p>这段回测中，没有订单因成交额上限缩量。</p>}
    </div>}
    <p className="footnote">以每只基金前日成交额乘选定比例，再除以前收价，向下取到 100 份整手。先判断开盘是否可交易，再限量，最后核对现金。
      限量包括完全跳过的买卖，未成交部分不追单。成交占比用模拟成交份额乘开盘价，再除以当日全天成交额，可能超过前日比例，不能证明开盘时一定能成交。
      {rows.some(b=>b.stats.unknown>0)?"缺少当日成交额的记录不参与最高占比统计。":""}</p>
  </div>;
}

export default function Liquidity(props:Props) {
  const [open,toggle]=useState(false);
  const active=props.run.params.liquidityPct;
  return <details className="panel lab-reference lab-compare" id="lab-liquidity" open={open}
    onToggle={e=>toggle(e.currentTarget.open)}>
    <summary><span>成交额压力测试 · {active?"前日限额 "+active+"%":"四档上限对比"}</span><ChevronDown/></summary>
    {open&&<Table {...props}/>}
  </details>;
}
