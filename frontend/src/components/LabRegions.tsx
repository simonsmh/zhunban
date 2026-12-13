"use client";

import { useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
import { ArrowLeft, ArrowLeftRight } from "lucide-react";
import { number } from "@/lib/investing";
import { fundColors, type LabData, type LabRun } from "@/lib/lab";
import { regionalSignals, regionLabels, type Region, type RegionalSignal } from "@/lib/regions";
import { change } from "./LabEvidence";

export const regionOptions=[["fixed","两地均分"],["ai","AI 分配"],["naive","近月分配"]] as const;

function subscribe(listener:()=>void) {
  window.addEventListener("hashchange",listener);
  window.addEventListener("popstate",listener);
  return ()=>{
    window.removeEventListener("hashchange",listener);
    window.removeEventListener("popstate",listener);
  };
}

export function useRegionalView() {
  return useSyncExternalStore(subscribe,
    ()=>location.hash==="#region" || location.hash==="#/lab#region",()=>false);
}

export function showLab(regional:boolean) {
  const prefix=location.hash.startsWith("#/")?"/lab":"";
  location.hash=prefix+(regional?(prefix?"#":"")+"region":"");
  scrollTo(0,0);
}

export function RegionLink({active}:{active:boolean}) {
  return <button className="button lab-mode" type="button" onClick={()=>showLab(!active)}>
    {active?<><ArrowLeft/>常规回测</>:<><ArrowLeftRight/>两地分配</>}</button>;
}

export function RegionalComparison({books,run,choose}:{books:LabRun[];run:LabRun;choose:(rule:Region)=>void}) {
  const [fixed,ai,naive]=books;
  const metric=(book:LabRun)=>book.stats.annual_pct??book.stats.return_pct;
  const delta=metric(ai)-metric(naive);
  return <section className="panel list-panel lab-compare" aria-labelledby="lab-regional-compare">
    <div className="row-between wrap"><h2 id="lab-regional-compare">三种分配方式</h2>
      <span className="muted">点击方案查看曲线和成交</span></div>
    <div className="table-scroll">
      <table className="clean-table numeric compact">
        <thead><tr><th>股票分配</th><th>扣费年化</th><th>最大回撤</th><th>资金加权年化</th><th>累计收益</th>
          <th>日均股票占比</th><th>年化波动</th><th>成本（元）</th><th>期末资产（元）</th></tr></thead>
        <tbody>{books.map(b=>{
          const s=b.stats, rule=b.params.region!;
          return <tr key={rule} data-selected={b===run} onClick={()=>choose(rule)}>
            <td><button type="button" aria-pressed={b===run}>{regionLabels[rule]}</button></td>
            <td>{change(s.annual_pct)}</td><td>{change(s.drawdown_pct)}</td><td>{change(s.xirr_pct)}</td>
            <td>{change(s.return_pct)}</td><td>{number(s.stock_pct)}%</td>
            <td>{s.volatility_pct===null?"—":number(s.volatility_pct)+"%"}</td>
            <td>{number(s.cost)}</td><td>{number(s.ending_value)}</td>
          </tr>;
        })}</tbody>
      </table>
    </div>
    <p className="footnote">AI 分配的{ai.stats.annual_pct===null?"累计收益":"扣费年化"}减去两地均分为 {change(metric(ai)-metric(fixed)," 个百分点")}，
      减去近月分配为 {change(delta," 个百分点")}。日均股票占比按实际模拟持仓计算，现金、整手限制和价格变动会使它偏离 40%。
      下方可换建仓月比较，整段收益更高不代表每个起点都更好。</p>
  </section>;
}

function Sequence({rows,rule,index,pick}:{rows:RegionalSignal[];rule:Region;index:number;pick:(i:number)=>void}) {
  const set=(i:number)=>pick(Math.max(0,Math.min(rows.length-1,i)));
  const move=(e:PointerEvent<HTMLDivElement>)=>{
    const box=e.currentTarget.getBoundingClientRect();
    set(Math.floor((e.clientX-box.left)*rows.length/box.width));
  };
  const key=(e:KeyboardEvent<HTMLDivElement>)=>{
    const next=({ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:rows.length-1,
      PageUp:index+12,PageDown:index-12} as Record<string,number>)[e.key];
    if (next!==undefined) { e.preventDefault();set(next); }
  };
  const selected=rows[index];
  const flat=rows.every(row=>row[rule][0]===20);
  return <div className="region-sequence">
    <div className="region-axis" aria-hidden><span>10</span><span>均分</span><span>10</span></div>
    <div className="region-bars" role="slider" aria-label="逐月两地目标，左右键查看" tabIndex={0}
      onPointerDown={move} onPointerMove={e=>{if (e.pointerType==="mouse"||e.buttons) move(e);}} onKeyDown={key}
      aria-valuemin={0} aria-valuemax={rows.length-1} aria-valuenow={index}
      aria-valuetext={selected.date+" 沪深300 "+selected[rule][0]+"%，标普500 "+selected[rule][1]+"%"}>
      {rows.map((r,i)=>{
        const tilt=r[rule][0]-20;
        return <span key={r.date} className={index===i?"active":""} aria-hidden>
          <i style={{top:(50-Math.max(tilt,0)*5)+"%",height:Math.abs(tilt)*5+"%",background:fundColors[tilt>0?0:1]}}/>
        </span>;
      })}
      {flat&&<small>所选月份始终两地均分</small>}
    </div>
    <div className="row-between">{rows.filter((_,i)=>i===0||i===rows.length-1||
      (rows.length>8&&i===Math.floor(rows.length/2))).map(r=><span key={r.date}>{r.date.slice(0,7)}</span>)}</div>
  </div>;
}

const pct=(v?:number)=>v===undefined?"—":number(v)+"%";
export function RegionalEvidence({data,run}:{data:LabData;run:LabRun}) {
  const [date,select]=useState("");
  const rule=run.params.region!;
  const rows=regionalSignals(data).filter(r=>r.date>=run.stats.start&&r.date<=run.stats.end);
  const index=rows.findIndex(r=>r.date===date);
  const current=index<0?rows.length-1:index;
  const r=rows[current], d=run.decisions[current];
  return <section className="panel list-panel lab-regions">
    <div className="row-between wrap">
      <h2>两地配比变化</h2>
      <select aria-label="两地分配月份" value={r.date} onChange={e=>select(e.target.value)}>
        {rows.slice().reverse().map(rec=><option key={rec.date}>{rec.date}</option>)}
      </select>
    </div>
    <div className="region-grid">
      <div>
        <div className="region-key"><strong>{regionLabels[rule]}</strong>{["沪深300","标普500"].map((s,i)=>
          <span key={s}><i style={{background:fundColors[i]}}/>{s} {r[rule][i]}%</span>)}</div>
        <Sequence rows={rows} rule={rule} index={current} pick={i=>select(rows[i].date)}/>
        <p className="footnote">每列一个月。相对各占 20% 的均分方案，向上表示多配沪深300，向下表示多配标普500。纵轴为多配的百分点，上方比例按整个账户计算。</p>
      </div>
      <div>
        <div className="table-scroll"><table className="clean-table numeric compact">
          <thead><tr><th>信号与目标</th><th>沪深300</th><th>标普500</th></tr></thead>
          <tbody><tr><td>AI 预测波动</td><td>{pct(r.ai_pct?.[0])}</td><td>{pct(r.ai_pct?.[1])}</td></tr>
          <tr><td>近月波动</td><td>{pct(r.naive_pct?.[0])}</td><td>{pct(r.naive_pct?.[1])}</td></tr>
          {regionOptions.map(([id,name])=><tr key={id} data-selected={rule===id}>
            <td>{name}</td><td>{r[id][0]}%</td><td>{r[id][1]}%</td></tr>)}</tbody>
        </table></div>
        <p className="footnote" aria-live="polite">{r.signal} 收盘后计算，{r.date} 开盘模拟。{!r.active&&"训练样本未满，两地各占 20%。"}
          {d.blocked.length>0&&"当天有开盘限制。"}{d.shortfalls.length>0&&"部分目标因现金不足未买足。"}</p>
      </div>
    </div>
    <p className="footnote">动态分配把较高的权重给预计波动较低的一方。沪深300 的权重为 40% 乘以标普波动率，再除以两者波动率之和，
      四舍五入到整数百分点，限制在 10% 至 30%。AI 使用滚动岭回归，近月法使用上月波动。标普波动按境内 ETF 计算，含汇率和场内溢价影响。</p>
  </section>;
}
