"use client";

import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import type { Diversification } from "@/lib/investing";
import input from "@/data/contributions.json";

const ranges={full:"全区间",validation:"2023 年起",development:"2017–2022 年",early:"2014–2016 年",since2017:"2017 年起"};
const fees={standard:"常规费用",stress:"压力费用"};
const names=["沪深300","标普500","黄金","国债"];
const ids=input.symbols;
const columns=["隔夜","日内","分红","成本","净贡献差"];
const groups=[["overnight_pp","隔夜价格"],["intraday_pp","日内价格"],["dividend_pp","现金分红"],
  ["commission_pp","佣金"],["slippage_pp","滑点"]] as const;
type Period=keyof typeof ranges;
type Cost=keyof typeof fees;
type Effect=Record<typeof groups[number][0]|"cost_pp"|"gross_pp"|"net_pp",number>;
type Details=Effect & {funds:Record<string,Effect>};
type Funded=Details & {initial:number;ending:number;annual_pct:number|null;return_pct:number;net_yuan:number};
type Row={start:string;end:string;sessions:number;complete:boolean;start_close:string;
  cross:Funded;base:Funded;diff:Details&{annual_pp:number|null}};
type Panel={total:Row;years:Record<string,Row>};
const panels:Record<Period,Record<Cost,Panel>>=input.periods;
export type Control={study:Diversification;period:Period;cost:Cost;select:(period:Period)=>void;change:(cost:Cost)=>void};
const f=new Intl.NumberFormat("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
const clean=(v:number)=>Math.abs(v)<.005?0:v;
const amount=(v:number)=>f.format(clean(v));
const signed=(v:number)=>(clean(v)>0?"+":"")+amount(v);
const hue=(v:number)=>clean(v)>0?"gain":clean(v)<0?"decline":"";
const decimal=(v:number)=>Number(v.toFixed(8));

function verify(row:Row) {
  const d=row.diff;
  const total=groups.reduce((sum,[key])=>sum+d[key],0);
  const gross=ids.reduce((sum,id)=>sum+d.funds[id].gross_pp,0);
  return Math.abs(total-d.net_pp)<1e-6 && Math.abs(gross+d.cost_pp-d.net_pp)<1e-6 &&
    Math.abs(row.cross.return_pct-row.base.return_pct-d.net_pp)<1e-6;
}

function exportBook(period:Period,cost:Cost) {
  const section=panels[period][cost];
  const lines=[["建仓区间","费用","区间或年份","开始","结束","交易日数","对照口径","项目",
    ...groups.map(([,title])=>title+"（百分点）"),"费用合计（百分点）","毛贡献（百分点）","净贡献（百分点）"]];
  for(const [year,row] of [["整个区间",section.total],...Object.entries(section.years)] as [string,Row][]) {
    for(const [key,title] of [["base","股债金均衡"],["cross","跨市场分散"],["diff","跨市场减均衡"]] as const) {
      const block=row[key];
      for(const [label,d] of [["合计",block],...ids.map((s,i)=>[names[i]+" "+s,block.funds[s]])] as [string,Effect][]) {
        lines.push([ranges[period],fees[cost],year,row.start,row.end,String(row.sessions),title,label,
          ...groups.map(([field])=>String(decimal(d[field]))),String(d.cost_pp),String(d.gross_pp),String(d.net_pp)]);
      }
    }
  }
  const body="\ufeff"+lines.map(r=>r.join(",")).join("\r\n")+"\r\n";
  const file=URL.createObjectURL(new Blob([body],{type:"text/csv;charset=utf-8"}));
  const anchor=document.createElement("a");
  anchor.href=file;anchor.download="准板-收益归因-"+ranges[period]+"-"+fees[cost]+".csv";
  document.body.append(anchor);anchor.click();anchor.remove();
  window.setTimeout(()=>URL.revokeObjectURL(file),15000);
}

function SignedRows({rows,extent}:{rows:[string,number][];extent:number}) {
  return <div className="source-bars">
    {rows.map(([label,v])=>{
      const w=50*Math.abs(v)/extent;
      return <div className="source-effect" key={label}>
        <span>{label}</span><div aria-hidden><i style={{width:w+"%",left:(v>=0?50:50-w)+"%"}} className={hue(v)}/></div>
        <b className={hue(v)}>{signed(v)}</b>
      </div>;
    })}
  </div>;
}

function initial(shared:boolean) {
  const [p,c,y]=shared?window.location.hash.slice(1).split("/"):[];
  return {
    period:p&&Object.hasOwn(ranges,p)?p as Period:"full" as const,
    cost:c&&Object.hasOwn(fees,c)?c as Cost:"standard" as const,year:y||"total",
  };
}

export default function CrossReport({control}:{control?:Control}) {
  const [local,set]=useState(()=>initial(!control));
  const {period,cost}=control??local;
  const panel=panels[period][cost];
  const yr=Object.hasOwn(panel.years,local.year)?local.year:"total";
  const row=yr==="total"?panel.total:panel.years[yr];
  const {cross,base,diff}=row;
  const years=Object.entries(panel.years);
  const annual=diff.annual_pp!==null;
  const pieces:[string,number][]=ids.map((s,i)=>[names[i],diff.funds[s].gross_pp]);
  pieces.push(["交易成本",diff.cost_pp]);
  const times:[string,number][]=groups.map(([key,name])=>[name,diff[key]]);
  const extent=Math.max(...[...pieces,...times].map(([,v])=>Math.abs(v)),.01);
  function update(p:Period,c:Cost,year:string) {
    if(control){
      if(p!==period)control.select(p);
      if(c!==cost)control.change(c);
    } else {
      location.hash=[p,c,year].join("/");
    }
    set({period:p,cost:c,year});
  }
  useEffect(()=>{
    if(control)return;
    const sync=()=>set(initial(true));
    window.addEventListener("hashchange",sync);
    return ()=>window.removeEventListener("hashchange",sync);
  },[control]);
  if(control) {
    const original=control.study.periods[period][cost];
    const mismatch=(["base","cross"] as const).some(side=>(
      Math.abs(original[side].return_pct-panel.total[side].return_pct)>.000051 ||
      Math.abs(original[side].ending_value-panel.total[side].ending)>.00501));
    if(mismatch||control.study.through!==input.through||control.study.archive_hash!==input.archives.cross)
      return <p role="alert">当前研究与归因使用的行情或结果不同，已暂停展示。</p>;
  }
  if(!verify(row))return <p role="alert">归因与账本金额不一致，已暂停展示。</p>;
  return <div className="cross-report">
    <div className="source-controls">
      <label>建仓区间<select value={period} onChange={e=>update(e.target.value as Period,cost,"total")}>
        {Object.entries(ranges).map(([k,label])=><option key={k} value={k}>{label}</option>)}
      </select></label>
      <div className="source-choice" role="group" aria-label="归因费用">
        {(["standard","stress"] as const).map(c=><button type="button" key={c} onClick={()=>update(period,c,yr)}
          aria-pressed={cost===c}>{fees[c]}</button>)}
      </div>
      <button type="button" className="source-export" onClick={()=>exportBook(period,cost)}><Download size={16}/>归因 CSV</button>
    </div>
    <div className="source-years" role="group" aria-label="查看贡献年份">
      {["total",...years.map(([year])=>year)].map(y=><button type="button" key={y} onClick={()=>update(period,cost,y)}
        aria-pressed={y===yr}>{y==="total"?"整段":y}</button>)}
    </div>
    <div className="source-dates" role="status">
      <span>{row.start} 至 {row.end} · {row.sessions.toLocaleString("zh-CN")} 个交易日</span>
      <span>{!annual&&!row.complete?"部分年份 · ":""}跨市场分散减股债金均衡</span>
    </div>
    <dl className="source-metrics">
      <div><dt>{annual?"累计收益差":"当期收益差"}</dt><dd className={hue(diff.net_pp)}>{signed(diff.net_pp)} <small>个百分点</small></dd></div>
      {annual?<div><dt>扣费年化差</dt><dd className={hue(diff.annual_pp!)}>{signed(diff.annual_pp!)} <small>个百分点</small></dd></div>:
        <div><dt>期初资产差</dt><dd>{signed((cross.initial-base.initial)/10000)} <small>万元</small></dd></div>}
      <div><dt>跨市场分散 · {annual?"年化":"收益"}</dt><dd>{signed(cross.annual_pct??cross.return_pct)}%</dd></div>
      <div><dt>股债金均衡 · {annual?"年化":"收益"}</dt><dd>{signed(base.annual_pct??base.return_pct)}%</dd></div>
    </dl>
    <div className="source-grid">
      <section>
        <div className="source-title"><h3>按基金拆分</h3><span>贡献差 · 百分点</span></div>
        <SignedRows rows={pieces} extent={extent}/>
        <p>四只基金的贡献包括价格涨跌和分红。黄金与国债的目标权重相同，整手限制和调仓数量仍会带来差额。</p>
      </section>
      <section>
        <div className="source-title"><h3>按交易时段拆分</h3><span>贡献差 · 百分点</span></div>
        <SignedRows rows={times} extent={extent}/>
        <p>隔夜按前收至本次开盘计算，日内按开盘至收盘计算。标普 500 ETF 用境内场内价格，包含汇率与溢价的影响。</p>
      </section>
    </div>
    <p className="source-notice">两张图分别加总到同一笔{annual?"累计":"当期"}收益差 {signed(diff.net_pp)} 个百分点，不能再相加。
      {annual?"每项贡献按建仓本金计算。年化按实际持有天数复合，不能按贡献直接相加。":"按各自上年末资产计算，首年按建仓本金计算。不同年份不能简单相加。"}</p>
    <section className="source-grid-table">
      <div className="source-title"><h3>基金与时段交叉核对</h3><span>单位 · 百分点</span></div>
      <div className="source-scroll table-scroll" tabIndex={0} role="region" aria-label="跨市场相对贡献明细">
        <table role="table"><thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">基金</th>
          {columns.map(c=><th key={c} role="columnheader" scope="col">{c}</th>)}</tr></thead>
          <tbody role="rowgroup">{[...ids,"total"].map((s,i)=>{
            const d=s==="total"?diff:diff.funds[s];
            return <tr key={s} role="row"><th scope="row" role="rowheader">{names[i]??"合计"}{ids[i]&&<small>{ids[i]}</small>}</th>
              {[d.overnight_pp,d.intraday_pp,d.dividend_pp,d.cost_pp,d.net_pp].map((v,j)=>
                <td key={j} role="cell" data-field={columns[j]} className={hue(v)}>{signed(v)}</td>)}</tr>;
          })}</tbody>
        </table>
      </div>
      <p>净贡献差已扣除交易成本。正数表示跨市场组合在该项贡献更高，负数表示贡献更低。各项均独立四舍五入。</p>
    </section>
    <div className="source-end">
      <p>跨市场期末资产 <b>¥{amount(cross.ending)}</b>，原均衡 <b>¥{amount(base.ending)}</b>。
        本期扣费盈亏分别为 ¥{amount(cross.net_yuan)} 和 ¥{amount(base.net_yuan)}。</p>
      <p>每个建仓区间均从 20 万元开始。沪深 300 从 40% 减至 20%，另配 20% 境内标普 500 ETF，两组黄金和国债各 30%。
        按月调仓，卖款当日可用。每边佣金和滑点{cost==="standard"?"均为 2.5":"分别为 5 和 10"} 个基点，最低佣金 5 元。
        选择单个年份时沿用已有账户。回测假设无法确保按开盘价足量成交。</p>
    </div>
  </div>;
}
