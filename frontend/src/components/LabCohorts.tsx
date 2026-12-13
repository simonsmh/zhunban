"use client";

import { useEffect, useState, type KeyboardEvent, type PointerEvent } from "react";
import { ArrowRight, ChevronDown, Download } from "lucide-react";
import { Segments } from "@/components/Investing";
import { beatsBoth, describe, rebuild, type Cohort } from "@/lib/cohorts";
import { number } from "@/lib/investing";
import { regionLabels } from "@/lib/regions";
import { mixWeights, symbols, type LabData, type Scenario } from "@/lib/lab";
import { costLabels, csv, download, freqLabels, planName } from "./LabControls";
import { change } from "./LabEvidence";

type Duration=36|60;
type Inputs={data:LabData;months:string[];p:Scenario;refPlan:Scenario;duration:Duration;selected?:string};
function save(rows:Cohort[],{p,refPlan,duration}:Inputs) {
  const custom=p.mix==="custom"||refPlan.mix==="custom";
  const columns=custom?["方案","对照"].flatMap(arm=>symbols.map(s=>arm+s+"权重%")):
    p.region?["另一对照","扣费盈亏","资金加权年化%","时间加权年化%","最大回撤%","最高占成交额%","缺成交额笔数","相对两组同时达标"]:[];
  const table=csv([["持有月数","建仓日","期末日","互不重叠","本金","每月追加","每组累计投入","调仓","可用资金",
    p.region?"股票目标%":"波动目标%","佣金bp","滑点bp","最低佣金","方案","扣费盈亏","资金加权年化%","时间加权年化%","最大回撤%","最高占成交额%","缺成交额笔数",
    "对照","扣费盈亏","资金加权年化%","时间加权年化%","最大回撤%","最高占成交额%","缺成交额笔数","资金加权年化差(百分点)",...columns,
      ...(p.liquidityPct?["前日成交额上限%","方案限量笔数","对照限量笔数","方案缺前额笔数","对照缺前额笔数",
        ...(p.region?["另一对照限量笔数","另一对照缺前额笔数"]:[])]:[])],
    ...rows.map(({current:v,reference:r,independent,diff,third:t},i)=>[duration,v.start,v.end,independent?"是":"否",p.capital,
      p.monthlyContribution,v.invested,freqLabels[p.frequency],costLabels[p.funding],p.region?40:p.budgetPct,p.commissionBp,
      p.slippageBp,p.minimum,planName(p),v.profit,v.xirr,v.twr,v.drawdown,v.participation,v.unknown,
      planName(refPlan),r.profit,r.xirr,r.twr,r.drawdown,r.participation,r.unknown,diff,
      ...(custom?[...mixWeights(p),...mixWeights(refPlan)]:t?
        [regionLabels[t.region],t.profit,t.xirr,t.twr,t.drawdown,t.participation,t.unknown,beatsBoth(rows[i])?"是":"否"]:[]),
      ...(p.liquidityPct?[p.liquidityPct,v.limited,r.limited,v.missingPrior,r.missingPrior,...(t?[t.limited,t.missingPrior]:[])]:[])])]);
  download("准板-逐月建仓-"+(p.region?planName(p)+"对"+planName(refPlan)+"-":"")+p.start+"至"+p.end+"-"+duration+"个月"+
    (custom?"-"+mixWeights(p).join("-")+"对"+mixWeights(refPlan).join("-"):"")+
    (p.liquidityPct?"-前日"+p.liquidityPct+"%":"")+".csv",table);
}

function Chart({rows,index,pick,max}:{rows:Cohort[];index:number;pick:(i:number)=>void;max:number}) {
  const key=(e:KeyboardEvent<HTMLDivElement>)=>{
    const next=({Home:0,End:rows.length-1,ArrowRight:index+1,ArrowLeft:index-1,PageUp:index+12,PageDown:index-12} as Record<string,number>)[e.key];
    if (typeof next!=="number") return;
    e.preventDefault();pick(Math.max(0,Math.min(next,rows.length-1)));
  };
  function point(e:PointerEvent<HTMLDivElement>) {
    const rect=e.currentTarget.getBoundingClientRect();
    const fraction=(e.clientX-rect.left)/rect.width;
    pick(Math.max(0,Math.min(rows.length-1,Math.floor(fraction*rows.length))));
  }
  const current=rows[index];
  return <div className="cohort-chart">
    <div className="cohort-scale" aria-hidden><span>+{number(max)}</span><span>0</span><span>−{number(max)}</span></div>
    <div className="cohort-bars" role="slider" aria-label="资金加权年化差，左右键逐月查看" tabIndex={0}
      aria-valuemin={0} aria-valuemax={rows.length-1} aria-valuenow={index}
      aria-valuetext={current.start+" 建仓，差值 "+number(current.diff)+" 个百分点"}
      onKeyDown={key} onPointerDown={point} onPointerMove={e=>{if(e.pointerType==="mouse"||e.buttons)point(e);}}>
      {rows.map((v,i)=><span aria-hidden key={v.start} className={index===i?"chosen":""}>
        <i style={{height:Math.abs(v.diff)*50/max+"%",top:v.diff>0?50-v.diff*50/max+"%":"50%",
          background:v.diff>=0?"var(--red)":"var(--green)"}}/>
      </span>)}
    </div>
    <div className="cohort-dates" aria-hidden>{rows.filter((_,i)=>i===0||i===rows.length-1||
      (i===Math.floor(rows.length/2)&&rows.length>=8)).map(row=><span key={row.start}>{row.start}</span>)}</div>
  </div>;
}

function Findings({rows,input,review}:{rows:Cohort[];input:Inputs;review:(c:Cohort)=>void}) {
  const summary=describe(rows);
  const [index,pick]=useState(()=>{
    const chosen=rows.findIndex(r=>r.start===input.selected);
    return chosen<0?summary.lag:chosen;
  });
  const {p,refPlan,duration}=input;
  const row=rows[index];
  return <div className="stack cohort-done">
    <div className="cohort-stats">
      <div>资金加权年化中位数<b>{change(summary.median)}</b></div>
      <div>亏损窗口<b>{summary.losses} / {rows.length}</b></div>
      <div>资金加权年化领先<b>{summary.wins} / {rows.length}</b></div>
      <div>三项同时达标<b>{summary.joint} / {rows.length}</b></div>
    </div>
    {row.third&&<p className="region-outcome">
      三项同时达标的窗口中，相对{planName(refPlan)}有 <b>{summary.joint} / {rows.length}</b>，
      相对{regionLabels[row.third.region]}有 <b>{summary.againstThird} / {rows.length}</b>，
      对两组都达标的有 <b>{summary.both} / {rows.length}</b>。
    </p>}
    <div className="row-between wrap">
      <h3>资金加权年化差 <small>百分点</small></h3>
      <button type="button" className="text-btn" onClick={()=>save(rows,input)}><Download/>逐月结果</button>
    </div>
    <p className="muted">{planName(p)} 减 {planName(refPlan)}。横轴是建仓月，向上为领先，向下为落后。</p>
    <Chart rows={rows} index={index} pick={pick} max={summary.max}/>
    <div className="row-between wrap">
      <select aria-label="逐月建仓起点" value={index} onChange={e=>pick(Number(e.target.value))}>
        {rows.map((v,i)=><option key={v.start} value={i}>{v.start} 建仓</option>)}
      </select>
      <div className="tools">
        <button type="button" className="text-btn" onClick={()=>pick(summary.lag)}>差值最低</button>
        <button type="button" className="text-btn" onClick={()=>pick(summary.low)}>年化最低</button>
      </div>
    </div>
    <p className="cohort-range" aria-live="polite">{row.current.start} 至 {row.current.end} · 各投入 ¥{number(row.current.invested,0)} ·
      年化差 {change(row.diff," 个百分点")}</p>
    <div className="table-scroll"><table className="clean-table numeric compact">
      <thead><tr><th>方案</th><th>资金加权年化</th><th>净值年化</th><th>扣费盈亏（元）</th><th>最大回撤</th><th>最高占全天成交额</th></tr></thead>
      <tbody>{[row.current,row.reference,...(row.third?[row.third]:[])].map((s,i)=><tr key={i}>
        <td>{i===2?regionLabels[row.third!.region]:planName(i?refPlan:p)}</td><td>{change(s.xirr)}</td><td>{change(s.twr)}</td><td>{change(s.profit,"")}</td>
        <td>{change(s.drawdown)}</td><td>{s.participation===null?"—":number(s.participation)+"%"}</td></tr>)}</tbody>
    </table></div>
    <div className="row-between wrap">
      <span className="muted">{row.third?"当前方案与所选对照":"两组"}扣费盈亏相差 {number(Math.abs(row.current.profit-row.reference.profit))} 元</span>
      <button type="button" className="text-btn" onClick={()=>review(row)}>查看这段回测<ArrowRight/></button>
    </div>
    <p className="footnote">三项达标指资金加权年化和净值年化都更高，最大回撤未加深。
      每隔 {duration} 个月取一个互不重叠的窗口，资金加权年化领先 {summary.independentWins} / {summary.independent} 次。
      同一行情在相邻窗口重复出现，不能当作未来胜率。
      {summary.highParticipation>0&&"有 "+summary.highParticipation+" 个窗口出现单笔模拟成交超过全天成交额的 5%，开盘未必能成交。"}
      {summary.missing>0&&"有 "+summary.missing+" 个窗口缺少部分成交额。"}</p>
  </div>;
}

function Compute({input,review}:{input:Inputs;review:(c:Cohort)=>void}) {
  const [result,finish]=useState<Cohort[]|null>(null);
  const [failed,fail]=useState(false);
  const {data,months,p,refPlan,duration}=input;
  useEffect(()=>{
    const stream=rebuild(data,months,p,refPlan,duration);
    const rows:Cohort[]=[];
    // Short batches let input, scroll and new settings cancel work without making a network request.
    function more() {
      try {
        const start=performance.now();
        do {
          const next=stream.next();
          if(next.done) { finish(rows); return; }
          rows.push(next.value);
        } while(performance.now()-start<8);
        timer=window.setTimeout(more,0);
      } catch { fail(true); }
    }
    let timer=window.setTimeout(more,0);
    return ()=>window.clearTimeout(timer);
  },[data,months,p,refPlan,duration]);
  if(failed)return <p role="alert" className="warning">账本未通过核验，已停止计算。</p>;
  if(!result)return <p role="status" className="muted">正在本机按建仓月逐笔重算…</p>;
  if(!result.length)return <p className="muted">请扩大回测区间。需要至少 {duration} 个完整月，下月出现交易日才确认上月已结束。</p>;
  return <Findings input={input} rows={result} review={review}/>;
}

export default function Cohorts({data,months,p,other,review,initial}:{data:LabData;months:string[];p:Scenario;
  other:Scenario;review:(c:Cohort,duration:Duration)=>void;initial?:{duration:Duration;selected:string}}) {
  const [open,toggle]=useState(Boolean(initial));
  const [duration,pick]=useState<Duration>(initial?.duration??36);
  const input={data,months,p,refPlan:other,duration,selected:initial?.duration===duration?initial.selected:undefined};
  return <details className="panel lab-reference lab-cohorts" id="lab-cohorts" open={open} onToggle={e=>toggle(e.currentTarget.open)}>
    <summary><span>逐月重新建仓 · 比较不同起点</span><ChevronDown/></summary>
    {open&&<div className="stack">
      <div className="row-between wrap"><h3>每个起点从现金开始</h3>
        <Segments label="重新建仓持有期" value={String(duration)} items={[["36","持有三年"],["60","持有五年"]]}
          set={v=>pick(v==="36"?36:60)}/></div>
      <p className="muted">沿用上方参数，首笔 {number(p.capital,0)} 元，次月起每月追加 {number(p.monthlyContribution,0)} 元。
        {p.liquidityPct?"各组单笔均按前日成交额的 "+p.liquidityPct+"% 限量。":""}按各期入金日期和期末资产比较结果。所有计算只在本机进行。</p>
      <Compute input={input} key={JSON.stringify([p,other.mix,other.model,other.region,other.weights,duration,data.through])}
        review={row=>review(row,duration)}/>
    </div>}
  </details>;
}
