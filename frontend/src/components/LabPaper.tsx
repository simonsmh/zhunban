"use client";

import { useEffect, useState } from "react";
import { ClipboardCheck, Download, ArrowUp } from "lucide-react";
import { number, localTime } from "@/lib/investing";
import { funds, symbols, type LabResponse, type Observation } from "@/lib/lab";
import { download } from "./LabControls";
import { change } from "./LabEvidence";

const arms=[["fixed","固定仓位"],["ai","AI 控仓"],["naive","近月控仓"]] as const;

function moveTo(id:string) {
  const node=document.getElementById(id);
  node?.scrollIntoView({block:"start"});
  node?.focus({preventScroll:true});
}

export function PaperLink() {
  return <button type="button" className="button lab-jump" onClick={()=>moveTo("paper")}>
    <ClipboardCheck/>AI 观察
  </button>;
}

function Results({state}:{state:Observation}) {
  const evals=state.evaluation;
  if(!state.sessions) return <p className="lab-wait">尚无核验后的收盘记录。只展示盘前目标，暂不计算成交或收益。</p>;
  return <>
    <div className="row-between wrap"><h3>登记后的模拟表现</h3>
      <span className="muted">{state.plan.first} 至 {state.through} · {number(state.sessions,0)} 个交易日</span></div>
    <div className="table-scroll"><table className="clean-table numeric compact">
      <thead><tr><th>方案</th><th>累计收益</th><th>最大回撤</th><th>期末资产（元）</th><th>年化收益</th>
        <th>年化波动</th><th>成交笔数</th><th>成本（元）</th><th>现金（元）</th></tr></thead>
      <tbody>{arms.map(([key,label])=>{
        const s=state.runs[key];
        return <tr key={key}><td>{label}</td><td>{change(s.cumulative_pct)}</td><td>{change(s.max_drawdown_pct)}</td>
          <td>{number(s.ending_value)}</td><td>{change(s.annualized_pct)}</td><td>{s.volatility_pct===null?"—":number(s.volatility_pct)+"%"}</td>
          <td>{s.trades}</td><td>{number(s.commission+s.slippage)}</td><td>{number(s.cash)}</td></tr>;
      })}</tbody>
    </table></div>
    <p className="footnote">不足一年不计算年化收益。已错过登记 {state.missed.length} 次，三组均保留原持仓。因开盘证据不全跳过标普 500 调仓 {state.skipped.length} 次。
      {evals.ai&&evals.naive?"在 "+evals.count+" 个完整预测月中，AI 误差较小的有 "+evals.wins+" 个。AI 和近月的平均绝对误差分别为 "+
        number(evals.ai.mae_pp,3)+" 和 "+number(evals.naive.mae_pp,3)+" 个百分点。":"尚无已结算的完整预测月。"}</p>
  </>;
}

export default function Paper({response}:{response:LabResponse}) {
  const {observation:state,observation_error:error,evidence,study}=response;
  const [selected,pick]=useState("");
  useEffect(()=>{
    if(location.hash==="#paper"||location.hash==="#/lab#paper") moveTo("paper");
  },[]);
  const latest=state?.records.at(-1);
  const record=state?.records.find(v=>v.session===selected)??latest;
  const plan=state?.plan;
  const verified=state && record && plan && state.schema==="zhunban.ai_shadow.v1" &&
    plan.prices_hash===study?.prices_hash && plan.model.protocol===study.risk.protocol && state.through<=study.through;
  return <section id="paper" tabIndex={-1} className="panel list-panel lab-paper" aria-labelledby="paper-heading">
    <div className="row-between wrap">
      <h2 id="paper-heading">AI 登记后对照</h2>
      {verified&&<button type="button" className="text-btn" onClick={()=>download("准板-AI登记-"+state.through+".json",
        JSON.stringify(state,null,2)+"\n")}><Download/>导出登记</button>}
    </div>
    {error&&<p role="status" className="warning">{error}</p>}
    {verified?<div className="stack">
      <p className="muted">跨市场分散 · 各 {number(plan.capital/10000,0)} 万元 · 每月调仓 · 波动目标 {plan.target_pct}%。
        三组仅使用前收现金。这里独立登记，调整上方的回测参数不会改变记录。</p>
      <Results state={state}/>
      <div className="row-between wrap"><h3>盘前模拟目标</h3>
        <select aria-label="查看 AI 登记日期" value={record.session} onChange={e=>pick(e.target.value)}>
          {state.records.slice().reverse().map(r=><option key={r.session} value={r.session}>{r.session}</option>)}
        </select>
      </div>
      <div className="lab-paper-grid">
        <div className="table-scroll paper-wide"><table className="clean-table numeric compact">
          <thead><tr><th>方案</th><th>预测波动</th><th>目标投入</th>{symbols.map((s,i)=>
            <th key={s}>{funds[i]}</th>)}</tr></thead>
          <tbody>{arms.map(([key,name])=><tr key={key}>
            <td>{name}</td><td>{key==="fixed"?"—":number(key==="ai"?record.forecast_pct:record.naive_pct)+"%"}</td>
            <td>{number(record.scale[key]*100)}%</td>{symbols.map(s=><td key={s}>{number(record.targets[key][s],0)}</td>)}
          </tr>)}</tbody>
        </table></div>
        <table className="clean-table numeric compact paper-narrow">
          <thead><tr><th>方案</th>{arms.map(([key,label])=><th key={key}>{label}</th>)}</tr></thead>
          <tbody>
            <tr><td>预测波动</td><td>—</td><td>{number(record.forecast_pct)}%</td><td>{number(record.naive_pct)}%</td></tr>
            <tr><td>目标投入</td>{arms.map(([key])=><td key={key}>{number(record.scale[key]*100)}%</td>)}</tr>
            {symbols.map((s,i)=><tr key={s}><td>{funds[i]}</td>
              {arms.map(([key])=><td key={key}>{number(record.targets[key][s],0)}</td>)}
            </tr>)}
          </tbody>
        </table>
        <div className="lab-paper-times">
          <div><span>前收信号</span><b>{record.signal}</b></div>
          <div><span>锁定时间</span><b>{record.recorded_at.slice(0,10)} {record.recorded_at.slice(11,19)}</b></div>
          <div><span>训练截至</span><b>{record.train_end} · {record.train_count} 月</b></div>
          {record.session===evidence?.session&&<>
            <div><span>六只 ETF 开盘</span><b>{evidence.domestic?localTime(evidence.domestic)+" 已核验":
              record.session>state.through?"待核验":"未留存"}</b></div>
            <div><span>标普 500 开盘</span><b>{evidence.cross?localTime(evidence.cross)+" 已核验":
              evidence.missed?"缺证据，跳过":"待核验"}</b></div>
          </>}
        </div>
      </div>
      <p className="footnote">表内四只基金按目标份额列示，成交受现金与整手限制。时间为北京时间。
        {record.partial&&"首月只观察剩余交易日，沿用月初预测，不计入整月误差。"}
        须在 {plan.window[0]} 至 {plan.window[1]}（不含）期间取得标普 500 ETF 同花顺、腾讯两份同日开盘记录，缺失则跳过这只基金。
        全部为模拟，不连接券商。</p>
      <div className="row-between wrap"><p className="footnote">本期登记摘要 <code title={record.hash}>{record.hash.slice(0,16)}…</code></p>
        <button type="button" className="text-btn" onClick={()=>moveTo("lab-start")}><ArrowUp/>返回回测</button>
      </div>
    </div>:!error&&<p className="footnote">{state?"观察与历史行情版本不一致，暂停展示。":"正在核对盘前登记。未满足日历和价格条件时不会补写历史目标。"}</p>}
  </section>;
}
