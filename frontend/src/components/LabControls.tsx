"use client";

import { useState, type FormEvent, type ReactNode } from "react";
import { Download, RotateCcw, SlidersHorizontal, X } from "lucide-react";
import { defaults, regionalDefaults, EQUITY, FLOW, INVESTED, PROFIT, methods, mixes, mixWeights, liquidityLevels, modelRows, symbols, validParams, type LabData, type LabRun, type Scenario } from "@/lib/lab";
import { number } from "@/lib/investing";
import { orders } from "@/lib/liquidity";
import { REGION_PROTOCOL, regionalSignals, regionLabels } from "@/lib/regions";

export const planName = (p:Scenario) => p.region?regionLabels[p.region]:mixes[p.mix]+" · "+methods[p.model];
export const costLabels = {open:"当日卖款可用",prefunded:"仅用前收现金"};
export const freqLabels = {monthly:"每月",quarterly:"每季"};

export function Sheet({title,icon,children,onClose,pressed}:{
  title:string;icon:ReactNode;pressed?:boolean;children:(close:()=>void)=>ReactNode;onClose?:()=>void;
}) {
  const [sheet, bind] = useState<HTMLDialogElement|null>(null);
  return <>
    <button className="button" type="button" aria-haspopup="dialog" aria-pressed={pressed} onClick={()=>sheet?.showModal()}>
      {icon}{title}
    </button>
    <dialog ref={bind} aria-label={title} className="lab-sheet" onClose={onClose}
      onClick={e=>{ if(e.target===e.currentTarget) sheet?.close(); }}>
      <div>
        <div className="row-between"><h2>{title}</h2>
          <button type="button" className="icon-btn" aria-label="关闭" onClick={()=>sheet?.close()}><X/></button>
        </div>
        {children(()=>sheet?.close())}
      </div>
    </dialog>
  </>;
}

type ConfigProps = {data:LabData;months:string[];p:Scenario;apply:(p:Scenario)=>void;resetComparison:()=>void};
export function Parameters({p,months,data,apply,resetComparison}:ConfigProps) {
  const [nonce,reset] = useState(0);
  const [error,showError] = useState("");
  const canLimit=data.entries.every(e=>e.prior_amount);
  function submit(e:FormEvent<HTMLFormElement>,close:()=>void) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const value = (key:string) => Number(fields.get(key));
    const next: Scenario = {
      ...p, start:String(fields.get("start")), end:String(fields.get("end")),
      frequency:!p.region&&fields.get("frequency")==="quarterly"?"quarterly":"monthly",
      funding:fields.get("funding")==="open"?"open":"prefunded",
      capital:value("capital"),monthlyContribution:value("monthlyContribution"),
      model:fields.get("model")==="ai"?"ai":fields.get("model")==="naive"?"naive":"off",
      budgetPct:p.region?p.budgetPct:value("budgetPct"),commissionBp:value("commissionBp"),
      slippageBp:value("slippageBp"),minimum:value("minimum"),
    };
    if (canLimit) {
      if (value("liquidity")) next.liquidityPct=value("liquidity");
      else delete next.liquidityPct;
    }
    if (!validParams(next,months)) { showError("起始月应早于或等于结束月，请核对设置。"); return; }
    apply(next); close();
  }
  return <Sheet title="回测参数" icon={<SlidersHorizontal/>} onClose={()=>{reset(n=>n+1);showError("");}}>
    {close=><form key={nonce+JSON.stringify(p)} onSubmit={e=>submit(e,close)}>
      <fieldset>
        <legend>区间与资金</legend>
        <div className="lab-fields">
          <label>起始月<select name="start" defaultValue={p.start}>{months.map(m=><option key={m}>{m}</option>)}</select></label>
          <label>结束月<select name="end" defaultValue={p.end}>{months.map(m=><option key={m}>{m}</option>)}</select></label>
          <label>初始本金（元）<input type="number" name="capital" defaultValue={p.capital} min={10000} max={1000000} step={1} required inputMode="numeric"/></label>
          <label>每月追加（元）<input type="number" min={0} max={100000} step={1} required name="monthlyContribution"
            defaultValue={p.monthlyContribution} inputMode="numeric"/></label>
          <label>调仓频率<select name="frequency" defaultValue={p.frequency} disabled={!!p.region}>
            <option value="monthly">月首交易日</option><option value="quarterly">季首交易日</option></select></label>
          <label>买入可用资金<select name="funding" defaultValue={p.funding}>
            <option value="prefunded">仅用前收现金</option><option value="open">当日卖款可用</option></select></label>
          {!p.region&&<><label>仓位管理<select name="model" defaultValue={p.model}>
            {Object.entries(methods).map(([key,label])=><option key={key} value={key}>{label}</option>)}
          </select></label>
          <label>年化波动目标（%）<input type="number" min={6} max={16} step="0.5" required name="budgetPct" defaultValue={p.budgetPct} inputMode="decimal"/></label></>}
        </div>
        <p>本金 1 万至 100 万元。次月起每月首个交易日开盘前追加 0 至 10 万元。{p.region?
          "两地分配按月调仓，股票目标合计 40%，参数与常规回测分开设置。":
          "季度调仓时，未到调仓日的追加款保留为现金。目标仅用于 AI 和近月控仓，实际波动可能更高。"}</p>
      </fieldset>
      <fieldset>
        <legend>每笔交易成本</legend>
        <div className="lab-fields three">
          <label>佣金（bp）<input type="number" min={0} max={50} step=".1" defaultValue={p.commissionBp} name="commissionBp" inputMode="decimal" required/></label>
          <label>滑点（bp）<input type="number" min={0} max={50} step=".1" defaultValue={p.slippageBp} name="slippageBp" inputMode="decimal" required/></label>
          <label>最低佣金（元）<input type="number" min={0} max={20} step=".1" defaultValue={p.minimum} name="minimum" inputMode="decimal" required/></label>
        </div>
        <p>买卖双边均计费，1 bp 为万分之一。按含滑点的成交额算佣金，单笔不足最低金额则补足。</p>
      </fieldset>
      {canLimit&&<fieldset>
        <legend>成交额限制</legend>
        <div className="lab-fields lab-cap-select">
          <label>每笔买卖上限<select name="liquidity" defaultValue={p.liquidityPct??0}>
            {liquidityLevels.map(n=><option key={n} value={n}>{n?"前日成交额的 "+n+"%":"不限"}</option>)}
          </select></label>
        </div>
        <p>按前一交易日成交额和收盘价算可交易手数，未成交部分不追单。启用后缺前日成交额则跳过该笔。实际开盘可能成交更少。</p>
      </fieldset>}
      {error && <p role="alert" className="warning">{error}</p>}
      <div className="lab-actions"><button type="button" className="text-btn"
        onClick={()=>{apply(p.region?regionalDefaults(data):defaults(data));resetComparison();close();}}><RotateCcw/>恢复默认</button>
        <button type="button" className="button" onClick={close}>取消</button><button type="submit" className="button primary">应用参数</button>
      </div>
    </form>}
  </Sheet>;
}

type Cell = string|number|null|undefined;
export function csv(rows:Cell[][]) {
  return "\uFEFF"+rows.map(row=>row.map(cell=>{
    const value = String(cell??"");
    return /[",\r\n]/.test(value) ? '"'+value.replaceAll('"','""')+'"' : value;
  }).join(",")).join("\r\n")+"\r\n";
}
export function download(name:string,text:string) {
  const url=URL.createObjectURL(new Blob([text],{type:name.endsWith(".json")?"application/json":"text/csv;charset=utf-8;"}));
  const a=document.createElement("a");
  a.download=name;a.href=url;document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),15000);
}
const round=(value:number|null,digits=6)=>value==null?"":Number(value.toFixed(digits));
export function Exports({data,run,books}:{data:LabData;run:LabRun;books:LabRun[]}) {
  const p=run.params;
  const within=(r:{date:string})=>r.date>=run.stats.start&&r.date<=run.stats.end;
  const regional=p.region?regionalSignals(data).filter(within):null;
  const records=regional?[]:modelRows(data,p).filter(within);
  const custom=books.length>6;
  const ratios=p.mix==="custom"?"-"+mixWeights(p).join("-"):"";
  const label=p.region?"两地股票-"+regionLabels[p.region]:mixes[p.mix]+ratios+"-"+methods[p.model];
  const name="准板-"+p.start+"至"+p.end+"-"+label+(p.liquidityPct?"-前日"+p.liquidityPct+"%":"")+"-";
  const orderFile=()=>csv([
    ["调仓日","前收日","代码","拟交易份额","前日成交额（元）","前收价","上限（%）","上限份额","开盘受限份额","限量未成交份额",
      "资金不足份额","成交份额","当日成交额（元）","占当日成交额（%）"],
    ...orders(data,run).map(v=>[v.date,v.signal,v.symbol,v.requested,v.before,v.price,p.liquidityPct,v.cap,
      v.blocked,v.limited,v.cash,v.filled,v.amount,round(v.participation)]),
  ]);
  const transactions=()=>csv([
    ["成交日期","基金代码","带方向份额","开盘价","成交价","佣金（元）","占全天成交额（%）"],
    ...run.trades.map(([day,sym,n,open,fill,fee],i)=>[day,sym,n,open,round(fill,9),round(fee,8),round(run.participation[i])]),
  ]);
  const curve=()=>csv([
    ["日期","单位净值","总资产（元）","回撤（%）","可用现金（元）","应收（元）",...symbols.map(s=>s+" 份额"),"当日追加（元）","累计投入（元）","扣费盈亏（元）"],
    ...run.daily.map((row,i)=>[row[0],round(row[1],10),round(row[EQUITY],4),round(run.drawdown[i][1]),round(row[2],4),
      round(row[3],2),...row.slice(4,8),row[FLOW],row[INVESTED],round(row[PROFIT],4)]),
  ]);
  const models=()=>regional?csv([
    ["月份首日","信号日","已完成预热","AI 沪深波动（%）","AI 标普波动（%）","近月沪深波动（%）","近月标普波动（%）",
      "均分沪深（%）","均分标普（%）","AI 沪深（%）","AI 标普（%）","近月沪深（%）","近月标普（%）","黄金（%）","国债（%）"],
    ...regional.map(r=>[r.date,r.signal,Number(r.active),...(r.ai_pct??[null,null]),...(r.naive_pct??[null,null]),
      ...r.fixed.slice(0,2),...r.ai.slice(0,2),...r.naive.slice(0,2),30,30]),
  ]):csv([
    ["模型月份","信号日","最晚训练日","训练月份数","AI 预测（%）","近月估计（%）","实现波动（%）","实际调仓目标倍数","截距","5日贡献","近月贡献","63日贡献","126日贡献"],
    ...records.map(f=>[f.date,f.signal,f.train_end,f.train_count,f.forecast_pct,f.naive_pct,
      f.realized_pct,run.decisions.find(d=>d.date===f.date)?.multiplier,f.intercept_pct,...(f.contributions_pp??[null,null,null,null])]),
  ]);
  const summary=()=>csv([
    ["组合","仓位","起点","截止","本金","调仓","资金",regional?"日均股票占比（%）":"目标波动（%）","佣金bp","滑点bp","最低佣金","年化（%）","累计（%）","最大回撤（%）","波动（%）","夏普","期末资产","费用","成交数","最长回撤天数","月追加","累计投入","扣费盈亏","资金加权年化XIRR（%）",
      ...(custom?symbols.map(s=>s+" 初始权重（%）"):[]),
      ...(p.liquidityPct?["前日成交额上限（%）","限量买入笔数","限量卖出笔数","缺前日成交额笔数","占当天成交额最高（%）"]:[])],
    ...books.map(({stats:s,params:b})=>[b.region?"两地股票":mixes[b.mix],b.region?regionLabels[b.region]:methods[b.model],s.start,s.end,p.capital,freqLabels[p.frequency],
      costLabels[p.funding],regional?round(s.stock_pct??null):p.budgetPct,p.commissionBp,p.slippageBp,p.minimum,round(s.annual_pct),round(s.return_pct),round(s.drawdown_pct),
      round(s.volatility_pct),round(s.sharpe),round(s.ending_value,4),round(s.commission+s.slippage,4),s.trades,s.longest?.days??0,p.monthlyContribution,s.invested,round(s.profit,4),round(s.xirr_pct),
      ...(custom?mixWeights(b):[]),
      ...(p.liquidityPct?[p.liquidityPct,s.limited_buys,s.limited_sells,s.missing_prior,round(s.participation_pct)]:[])]),
  ]);
  const audit=()=>JSON.stringify({schema:p.liquidityPct?"zhunban.liquidity.book.v1":regional?"zhunban.region.book.v1":ratios?"zhunban.lab.book.v3":"zhunban.lab.book.v2",through:data.through,data_hash:data.data_hash,
    ...(p.liquidityPct?{turnover_hash:data.turnover_hash??null,orders:orders(data,run),
      limited_fields:["symbol","unfilled","requested","cap","prior_amount","prior_price"]}:{}),
    ...(ratios||regional||p.liquidityPct?{forecast_origin:"local_research",registered:false}:{}),
    ...(regional?{region_protocol:REGION_PROTOCOL}:{}),
    prices_hash:data.prices_hash,pair_hash:data.pair_hash,protocol:data.risk.protocol,symbols,forecasts:regional??records,
    daily_fields:["date","nav","cash","receivable",...symbols,"contribution","invested","equity","profit"],
    effects_pp:[...symbols,"costs"],trade_fields:["date","symbol","units","open","fill","commission"],...run});
  return <Sheet title="导出" icon={<Download/>}>{close=><>
    <p>{planName(p)}{ratios&&" · "+mixWeights(p).join(" / ")+" %"} · {run.stats.start} 至 {run.stats.end}
      {p.liquidityPct?" · 前日限额 "+p.liquidityPct+"%":""}</p>
    <div className="lab-exports">
      {p.liquidityPct?<button className="button" type="button" onClick={()=>{
        download(name+"委托与未成交.csv",orderFile());close();
      }}><Download/>委托与未成交<small>CSV</small></button>:null}
      {([[regional?"三组对照":custom?"九组对照":"六组对照",summary,books.length],["每日净值与持仓",curve,run.daily.length],["逐笔模拟成交",transactions,run.trades.length],
        [regional?"逐月两地配比":"逐月波动预测",models,regional?.length??records.length],["完整账本",audit,null]] as const).map(([label,make,n])=>
        <button key={label} className="button" type="button" onClick={()=>{
          download(name+label+(n===null?".json":".csv"),make());close();
        }}><Download/>{label}<small>{n===null?"JSON":number(n,0)+" 行 CSV"}</small></button>)}
    </div>
    {p.liquidityPct?<p>委托表每笔以份额计，买入为正、卖出为负。拟交易份额等于实际模拟成交加上开盘、限量和资金三个环节未成交的份额。</p>:null}
    <p>完整账本含参数、模型预测、调仓记录、现金和成交。净值首行是建仓前收盘。{regional?"两地配比按整个账户的百分比记录，训练期内两地各占 20%。":"波动预测的最后一个月可能尚未结算。"}</p>
  </>}</Sheet>;
}
