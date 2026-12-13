"use client";

import { useState } from "react";
import { ChartPie, Check, Equal } from "lucide-react";
import { fundColors, funds, mixes, mixWeights, symbols, validWeights, weights, type Preset, type Scenario } from "@/lib/lab";
import { Sheet } from "./LabControls";

type Props={p:Scenario;apply:(next:Scenario)=>void};
function Draft({p,apply,close}:Props & {close:()=>void}) {
  const [draft,set]=useState(()=>(p.weights??mixWeights(p)).map(String));
  const values=draft.map(n=>/^\d{1,3}$/.test(n)&&Number(n)<=100?Number(n):NaN);
  const total=values.reduce((a,b)=>a+b,0);
  const valid=validWeights(values);
  const same=(Object.keys(weights) as Preset[]).find(m=>weights[m].every((n,i)=>n===values[i]));
  const adjust=(id:number,text:string)=>set(draft.map((v,i)=>i===id?text:v));
  const balance=100-values[0]-values[1]-values[2];
  const canFill=balance>=0&&balance<=100&&balance!==values[3];
  return <form className="lab-edit" onSubmit={e=>{
    e.preventDefault();
    if (!valid) return;
    apply({...p,mix:same??"custom",weights:same?undefined:values});
    close();
  }}>
    <p>输入 0 至 100 的整数，合计 100%。设为 0 可移除该基金。控仓方式和交易成本沿用当前设置。</p>
    <div className="row-between wrap lab-edit-shortcuts">
      <button className="text-btn" type="button" onClick={()=>set(["25","25","25","25"])}><Equal/>四只等权</button>
      <button className="text-btn" type="button" disabled={!canFill} onClick={()=>adjust(3,String(balance))}>
        {canFill?"国债调至 "+balance+"%":"国债补足余量"}</button>
    </div>
    <div className="lab-edit-list">{funds.map((title,i)=><div className="lab-edit-fund" key={title}>
      <label htmlFor={"lab-percent-"+i}><strong><i style={{background:fundColors[i]}}/>{title}</strong>
        <small>{symbols[i]}</small></label>
      <input type="range" min="0" max="100" step="1" value={Number.isFinite(values[i])?values[i]:0}
        aria-label={title+"占比滑块"} aria-valuetext={(Number.isFinite(values[i])?values[i]:0)+"%"}
        style={{accentColor:fundColors[i]}} onChange={e=>adjust(i,e.target.value)}/>
      <div><input type="number" required aria-label={title+"权重"} aria-invalid={!Number.isFinite(values[i])}
        value={draft[i]} id={"lab-percent-"+i} min="0" max="100" step="1" inputMode="numeric"
        onChange={e=>adjust(i,e.target.value)}/>%</div>
    </div>)}</div>
    <div role="status" className="row-between wrap lab-edit-total" data-valid={valid}>
      <strong>{Number.isFinite(total)?"合计 "+total+"%":"配比无效"}</strong>
      <span>{valid?<><Check size={17}/>{same?"与"+mixes[same]+"相同":"可以回测"}</>:!Number.isFinite(total)?
        "每项需填 0 至 100 的整数":total<100?"还需分配 "+(100-total)+"%":"请减少 "+(total-100)+"%"}</span>
    </div>
    <p>用所选配比在本机重算历史波动预测、净值和成交。反复调参会放大历史表现，结果不计入已登记的 AI 观察。</p>
    <div className="lab-actions">
      <button type="button" className="text-btn" onClick={()=>set(weights.cross.map(String))}>跨市场配比</button>
      <button type="button" className="button" onClick={close}>取消</button>
      <button type="submit" className="button primary" disabled={!valid}>{same?"切换组合":"应用配比"}</button>
    </div>
  </form>;
}

export default function WeightEditor({p,apply}:Props) {
  const [nonce,reset]=useState(0);
  return <Sheet title="自定配比" icon={<ChartPie/>} pressed={p.mix==="custom"} onClose={()=>reset(n=>n+1)}>
    {close=><Draft key={nonce+p.mix+(p.weights?.join(",")??"")} p={p} apply={apply} close={close}/>}
  </Sheet>;
}
