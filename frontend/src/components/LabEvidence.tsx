"use client";

import { memo, useRef, useState, type ReactNode } from "react";
import type { LabOption } from "@/lib/lab";
import { Activity, ArrowRight, Check, ChevronDown, ChevronLeft, ChevronRight } from "lucide-react";
import { locateSection } from "./LabSections";
import { Segments } from "@/components/Investing";
import { direction, number, percent } from "@/lib/investing";
import { fundColors as colors, funds, methods, mixes, symbols, mixWeights, modelRows, type LabData, type LabRun, type Mix, type Model, type Scenario } from "@/lib/lab";
import { REGION_PROTOCOL, regionLabels } from "@/lib/regions";
import { costLabels, freqLabels, planName } from "./LabControls";

export function change(n:number|null,unit="%") {
  return <span className={direction(n)}>{unit==="%" ? percent(n) : n===null ? "—" : (n>0?"+":"")+number(n)+unit}</span>;
}
function Stat({label,children}:{label:string;children:ReactNode}) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>;
}
const fmt = (n:number|null) => n===null ? "—" : number(n)+"%";
const relative=(a:number|null,b:number|null) => a===null || b===null?null:a-b;

export function Allocation({data,run}:{data:LabData;run:LabRun}) {
  const {params:p,decisions} = run;
  const latest=decisions.at(-1)!;
  const f=modelRows(data,p).find(r=>r.date===latest.date)!;
  const pieces=[...(latest.weights??mixWeights(p)).map(n=>n*latest.multiplier),100*(1-latest.multiplier)];
  const risk=latest.regional_pct;
  return <section className="panel analysis-panel lab-allocation">
    <div className="row-between wrap"><h2>目标配置</h2><time>{latest.date}</time></div>
    <div className="lab-weights" aria-hidden>{pieces.map((v,i)=>v>0&&
      <span key={i} style={{width:v+"%",background:colors[i]}}/>)}</div>
    <dl className="lab-pieces">{pieces.map((v,i)=>v>0&&<div key={i}>
      <dt><i style={{background:colors[i]}}/>{funds[i]??"现金"}</dt><dd>{number(v,v%1===0?0:1)}%</dd>
    </div>)}</dl>
    {p.region?<div className="lab-model">
      <div className="row-between"><strong><Activity size={17}/>{regionLabels[p.region]}</strong><small>{latest.signal} 信号</small></div>
      <div className="lab-signal">
        <span>沪深波动<b>{fmt(risk?.[0]??null)}</b></span><span>标普波动<b>{fmt(risk?.[1]??null)}</b></span>
        <span>日均股票<b>{fmt(run.stats.stock_pct??null)}</b></span>
      </div>
      <p>{p.region==="fixed"?"各占账户 20%，无需波动信号。":!risk?"训练期未满，采用两地均分。":
        "按"+(p.region==="ai"?"预测的月度":"最近完整月份的")+"年化波动率分配，波动较低的一方权重更大。"}
        {latest.blocked.length>0&&"本月有开盘限制。"}日均股票占比按全区间收盘持仓计算。</p>
    </div>:<div className="lab-model">
      <div className="row-between"><strong><Activity size={17}/>调仓月波动预测</strong><small>年化口径</small></div>
      <div className="lab-signal">
        <span>AI 预测<b>{fmt(f.forecast_pct)}</b></span><span>近月估计<b>{fmt(f.naive_pct)}</b></span>
        <span>波动目标<b>{fmt(p.budgetPct)}</b></span>
      </div>
      <p>{p.model==="off" ? "固定仓位，预测仅作对照。" : latest.estimate_pct===null ?
        "训练历史不足，维持固定仓位。" : methods[p.model]+"，目标投入 "+number(latest.multiplier*100)+"%。"}
        {latest.blocked.length>0&&"有未满足开盘条件的调仓。"}实际持仓受现金与整手限制。</p>
    </div>}
  </section>;
}

type Stats = LabRun["stats"];
type Metric = { group:string; title:string; value:(s:Stats)=>ReactNode };
export function ScenarioTable({books,run,choose}:{books:LabRun[];run:LabRun;choose:(book:LabRun)=>void}) {
  const [group,setGroup]=useState("main");
  const regional=!!run.params.region;
  const annual=run.stats.annual_pct!==null;
  const columns:Metric[]=[
    {group:"main",title:annual?"扣费年化":"累计收益",value:s=>change(s.annual_pct??s.return_pct)},
    {group:"main",title:"最大回撤",value:s=>change(s.drawdown_pct)},
    {group:"cash",title:"扣费盈亏（元）",value:s=>change(s.profit,"")},
    {group:"cash",title:"期末资产（元）",value:s=>number(s.ending_value)},
    {group:"rate",title:annual?"累计收益":"扣费年化",value:s=>change(annual?s.return_pct:s.annual_pct)},
    {group:"rate",title:"资金加权年化",value:s=>change(s.xirr_pct)},
    {group:"risk",title:"年化波动",value:s=>fmt(s.volatility_pct)},
    {group:"risk",title:"夏普",value:s=>number(s.sharpe)},
    regional?{group:"cost",title:"日均股票占比",value:s=>fmt(s.stock_pct??null)}
      :{group:"cost",title:"收缩次数",value:s=>s.scaled_count+" / "+s.decisions},
    {group:"cost",title:"总成本（元）",value:s=>number(s.slippage+s.commission)},
  ];
  return <>
    <div className="row-between wrap">
      <h2 id={regional?"lab-regional-compare":"lab-same"}>{regional?"三种分配方式":"同条件对照"}</h2>
      <select aria-label="对比指标" value={group} onChange={e=>setGroup(e.target.value)}>
        <option value="main">收益和回撤</option>
        <option value="cash">盈亏和资产</option>
        <option value="rate">收益率</option>
        <option value="risk">波动和夏普</option>
        <option value="cost">仓位和成本</option>
      </select>
    </div>
    <div className="table-scroll" data-metrics={group}>
      <table className="clean-table numeric compact">
        <thead><tr><th>{regional?"股票分配":"组合与仓位"}</th>
          {columns.map(c=><th scope="col" key={c.title} data-extra={c.group!==group}>{c.title}</th>)}
        </tr></thead>
        <tbody>{books.map(book=>{
          const selected=book===run,{mix,model,region}=book.params;
          return <tr key={region||mix+model} data-selected={selected} onClick={()=>choose(book)}>
            <td><button type="button" aria-pressed={selected}>
              {region?regionLabels[region]:<span>{mixes[mix]}<small>{methods[model]}</small></span>}
              {selected?<Check/>:<ArrowRight/>}
            </button></td>
            {columns.map(c=><td key={c.title} data-extra={c.group!==group}>{c.value(book.stats)}</td>)}
          </tr>;
        })}</tbody>
      </table>
    </div>
    <div className="lab-comparison-choice row-between wrap">
      <span aria-live="polite">已选 {planName(run.params)}</span>
      <button type="button" className="text-btn" onClick={()=>locateSection("lab-trend")}>查看走势<ArrowRight/></button>
    </div>
  </>;
}

type Results = {options:LabOption[];run:LabRun;choose:(mix:Mix,model:Model)=>void};
export function Comparisons({options,run,choose}:Results) {
  const books=options.map(book=>book.read());
  const p=run.params, ai=books.find(b=>b.params.mix===p.mix&&b.params.model==="ai")!;
  const fixed=books.find(b=>b.params.mix===p.mix&&b.params.model==="off")!;
  const diff=relative(ai.stats.annual_pct,fixed.stats.annual_pct);
  const delta=ai.stats.drawdown_pct-fixed.stats.drawdown_pct;
  return <section className="panel list-panel lab-compare" id="lab-compare" tabIndex={-1} aria-labelledby="lab-same">
    <ScenarioTable books={books} run={run} choose={book=>choose(book.params.mix,book.params.model)}/>
    <p className="footnote">{mixes[p.mix]}采用 AI 控仓，相对固定仓位的{diff===null?"累计收益差为 ":"年化差为 "}
      {change(diff??ai.stats.return_pct-fixed.stats.return_pct," 个百分点")}，最大回撤{Math.abs(delta)<.005?
        "持平":(delta>0?"变浅 ":"加深 ")+number(Math.abs(delta))+" 个百分点"}。收缩次数指调仓目标低于原配置的次数，含因整手约束未成交的情况。
      夏普按无风险利率为零计算。</p>
  </section>;
}

export function RiskEvidence({data,run}:{data:LabData;run:LabRun}) {
  const {params:p,stats:s}=run;
  const [month,pick]=useState("");
  const detail=useRef<HTMLSelectElement>(null);
  const rows=modelRows(data,p).filter(r=>r.date>=s.start&&r.date<=s.end);
  const done=rows.filter(r=>r.forecast_pct!==null&&r.realized_pct!==null&&r.naive_pct!==null);
  const high=done.filter(r=>r.realized_pct!>p.budgetPct);
  const misses=high.filter(r=>r.forecast_pct!<=p.budgetPct).sort((a,b)=>b.realized_pct!-a.realized_pct!);
  const scores=(key:"forecast_pct"|"naive_pct")=>{
    const hit=high.filter(f=>f[key]!>p.budgetPct).length;
    const mae=done.reduce((sum,f)=>sum+Math.abs(f[key]!-f.realized_pct!),0)/done.length;
    const falseAlarms=done.filter(f=>f[key]!>p.budgetPct&&f.realized_pct!<=p.budgetPct).length;
    return {mae,hit,falseAlarms};
  };
  const r=rows.find(v=>v.date===month)??rows.at(-1)!;
  const factors=r.contributions_pp;
  const max=factors?Math.max(...factors.map(Math.abs),.00001):1;
  const selected=run.decisions.find(d=>d.date===r.date);
  return <section className="panel list-panel lab-forecast" id="lab-predictions">
    <div className="row-between wrap"><h2>AI 预测复核</h2>
      <span className="muted">{mixes[p.mix]} · {done.length} 个已结算预测月</span></div>
    <div className="lab-diagnostics">
      <div>{done.length>0 ? <>
        <div className="table-scroll"><table className="clean-table numeric compact">
          <thead><tr><th>模型</th><th>平均绝对误差</th><th>超标识别</th><th>误报</th></tr></thead>
          <tbody>{(["forecast_pct","naive_pct"] as const).map(key=>{
            const v=scores(key);
            return <tr key={key}><td>{key==="forecast_pct"?"AI 岭回归":"近月波动"}</td><td>{number(v.mae,3)} 个百分点</td>
              <td>{high.length?v.hit+" / "+high.length:"无超标月"}</td><td>{v.falseAlarms} 月</td></tr>;
          })}</tbody></table></div>
        <p className="footnote">当月实际年化波动率超过 {p.budgetPct}% 就算超标。AI 漏判 {misses.length} 个月。
          {misses.length>0&&<button type="button" className="text-btn" onClick={()=>{
            pick(misses[0].date);
            detail.current?.focus({preventScroll:true});
            detail.current?.closest(".lab-model")?.scrollIntoView({block:"center"});
          }}>
            查看漏判中波动最高的月份<ArrowRight/></button>}</p>
      </> : <p className="footnote">所选区间尚无已结算的 AI 预测月。</p>}
      <p className="footnote">用过去 5 日、上月、63 日和 126 日的波动率训练岭回归。每月只使用当时已结束的 24 至 60 个完整训练月，
        对照模型沿用上月波动。两者都以固定权重组合的日总回报为预测对象，和含费用及仓位漂移的账户波动率有差异。</p>
      </div>
      <div className="lab-model">
        <div className="row-between wrap"><strong>预测拆解</strong>
          <select ref={detail} aria-label="查看预测月份" value={r.date} onChange={e=>pick(e.target.value)}>
            {rows.slice().reverse().map(f=><option key={f.date} value={f.date}>{f.date.slice(0,7)}
              {misses.includes(f)?" · 漏判":""}</option>)}
          </select>
        </div>
        <div className="lab-signal">
          <span>AI 预测<b>{fmt(r.forecast_pct)}</b></span><span>近月估计<b>{fmt(r.naive_pct)}</b></span>
          <span>实际波动<b>{r.realized_pct===null?"未结算":fmt(r.realized_pct)}</b></span>
        </div>
        {factors&&<div className="lab-factor-list">{factors.map((v,i)=>
          <SignedBar key={i} name={["5 日","上月","63 日","126 日"][i]} value={v} max={max} neutral/>)}</div>}
        <p>{factors ? "截距 "+number(r.intercept_pct)+"%，各因子贡献按百分点计。训练至 "+r.train_end+"，共 "+r.train_count+" 个月。":
          "训练期未满，模型不调整仓位。"}{selected ? "本次目标投入 "+number(selected.multiplier*100)+"%。":"本月不调仓。"}</p>
      </div>
    </div>
  </section>;
}

function SignedBar({name,value,max,neutral=false}:{name:string;value:number;max:number;neutral?:boolean}) {
  const width=Math.abs(value)/max*50;
  return <div className="lab-bar">
    <span>{name}</span><i aria-hidden><span style={{left:(value<0?50-width:50)+"%",width:width+"%",
      background:neutral?(value<0?"#7791ae":"#3156c8"):(value<0?"var(--green)":"var(--red)")}}/></i>
    <b className={neutral?"":direction(value)}>{value>0?"+":""}{number(value)}</b>
  </div>;
}

export function Costs({run}:{run:LabRun}) {
  const s=run.stats, p=run.params;
  const contributions=run.effects;
  const largest=Math.max(.00001,...contributions.map(Math.abs));
  return <div className="split-panels">
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>收益来源</h2><small className="muted">累计贡献 · 百分点</small></div>
      <div className="lab-attribution">{contributions.map((v,i)=>
        !mixWeights(p)[i]&&i<4 ? null :
        <SignedBar key={i} name={funds[i]??"交易成本"} value={v} max={largest}/>)}</div>
      <dl className="stat-list"><Stat label="累计收益">{change(s.return_pct)}</Stat>
        <Stat label="其中现金分红（已计入）">¥{number(s.dividends)}</Stat></dl>
      <p className="footnote">{s.contributions?"每次追加按前收单位净值增发份额。价格损益、分红和费用逐段按当时总份额折算。":"价格损益和分红按期初本金折算。"}佣金与滑点单列，合计为时间加权累计收益。</p>
    </section>
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>成交与资金约束</h2><small className="muted">{costLabels[p.funding]}</small></div>
      <dl className="stat-list">
        <Stat label="佣金 / 滑点">¥{number(s.commission)} / ¥{number(s.slippage)}</Stat>
        {mixWeights(p)[3]?<Stat label="平均现金占比 / 国债空仓">{fmt(s.cash_pct)} / {number(s.no_bonds,0)} 天</Stat>:
          <Stat label="平均现金占比">{fmt(s.cash_pct)}</Stat>}
        <Stat label={s.contributions?"买款超过前收现金及追加":"买款超过前收现金"}>{s.used_same_day_cash} / {s.decisions} 次调仓</Stat>
        <Stat label="现金不足缩量或跳过 / 开盘受限">{s.cash_shortfalls} / {s.blocked} 笔</Stat>
        {p.liquidityPct?<Stat label={"前日限额 "+p.liquidityPct+"% · 买入 / 卖出受限"}>{s.limited_buys} / {s.limited_sells} 笔</Stat>:null}
        <Stat label="单笔占全天成交额最高">{fmt(s.participation_pct)}</Stat>
      </dl>
      <p className={s.above_five?"warning":"footnote"}>
        {s.fund&&<>{s.day} 的 {s.fund} 占比最高。共 {s.above_five} 笔超过全天成交额的 5%。</>}
        {s.unknown>0&&s.unknown+" 笔无全天成交额，未参与统计。"}当日成交额仅作事后核对，开盘无法保证足量成交。</p>
    </section>
  </div>;
}

export function Ledger({run,date,setDate}:{run:LabRun;date:string;setDate:(date:string)=>void}) {
  const {stats:s,params:p}=run;
  const d=run.decisions.find(t=>t.date===date)??run.decisions.at(-1)!;
  const day=run.daily.find(r=>r[0]===d.date)!;
  const index=run.decisions.indexOf(d);
  const rows=symbols.flatMap((symbol,i)=>{
    if (!mixWeights(p)[i]) return [];
    const t=run.trades.find(item=>item[0]===d.date&&item[1]===symbol);
    const short=d.shortfalls.find(v=>v[0]===symbol),blocked=d.blocked.some(v=>v[0]===symbol);
    const limit=d.limited?.find(v=>v[0]===symbol);
    const reason=blocked?"开盘受限":[
      limit&&(limit[4]===null?"缺前日成交额":(limit[1]>0?"限量少买 ":"限量少卖 ")+number(Math.abs(limit[1]),0)+" 份"),
      short&&"资金少买 "+number(short[1],0)+" 份",
    ].filter(Boolean).join(" · ");
    const status=reason||(t?"已模拟成交":"无需调仓");
    return [{symbol,name:funds[i],weight:d.weights?.[i],target:number(d.targets[i],0),quantity:t?.[2],
      opening:number(t?.[3],3),execution:number(t?.[4],6),commission:number(t?.[5]),
      units:number(day[4+i] as number,0),status,reason}];
  });
  return <section className="panel list-panel" id="lab-orders" tabIndex={-1} aria-label="调仓明细">
    <div className="row-between wrap"><h2>调仓明细</h2>
      <div className="order-dates">
        <button className="icon-btn" aria-label="上一次调仓" type="button" disabled={index===0}
          onClick={()=>setDate(run.decisions[index-1].date)}><ChevronLeft/></button>
        <div className="lab-period">
          <span aria-hidden>{d.date}<ChevronDown/></span>
          <select aria-label="调仓日期" value={d.date} onChange={e=>setDate(e.target.value)}>
            {run.decisions.slice().reverse().map(t=><option key={t.date} value={t.date}>
              {t.date}{t.blocked.length?" · 开盘受限":""}{t.limited?.length?" · 限量":""}{t.shortfalls.length?" · 现金不足":""}
            </option>)}
          </select>
        </div>
        <button className="icon-btn" aria-label="下一次调仓" type="button" disabled={index===run.decisions.length-1}
          onClick={()=>setDate(run.decisions[index+1].date)}><ChevronRight/></button>
      </div>
    </div>
    <p className="muted">{freqLabels[p.frequency]}调仓 · {d.signal} 收盘信号 · 目标投入 {fmt(d.multiplier*100)} · 前收现金 ¥{number(d.pre_cash)}{d.contribution>0&&" · 当日追加 ¥"+number(d.contribution)}</p>
    <div className="table-scroll order-table"><table className="clean-table numeric compact">
      <thead><tr><th>基金</th>{p.region&&<th>目标比例</th>}<th>目标份额</th><th>成交份额</th><th>开盘价</th><th>含滑点成交价</th>
        <th>佣金（元）</th><th>成交后份额</th><th>执行情况</th></tr></thead>
      <tbody>{rows.map(row=><tr key={row.symbol}>
        <td>{row.name}<small>{row.symbol}</small></td>
        {p.region&&<td>{row.weight}%</td>}<td>{row.target}</td>
        <td>{row.quantity?(row.quantity>0?"+":"")+number(row.quantity,0):"—"}</td>
        <td>{row.opening}</td><td>{row.execution}</td><td>{row.commission}</td>
        <td>{row.units}</td><td>{row.status}</td>
      </tr>)}</tbody>
    </table></div>
    <div className="order-cards">
      {rows.map(row=><details key={row.symbol}>
        <summary>
          <span>{row.name}<small>{row.symbol}</small></span>
          <span>{row.quantity?(row.quantity>0?"买入 ":"卖出 ")+number(Math.abs(row.quantity),0)+" 份":row.reason?"未成交":"无需调仓"}
            <small data-warning={!!row.reason}>{row.reason||"调仓后 "+row.units+" 份"}</small>
          </span>
          <ChevronDown/>
        </summary>
        <dl>
          <Stat label="目标份额">{row.target}{p.region&&"（"+row.weight+"%）"}</Stat>
          <Stat label="成交后份额">{row.units}</Stat>
          <Stat label="开盘价（元）">{row.opening}</Stat>
          <Stat label="含滑点成交价（元）">{row.execution}</Stat>
          <Stat label="佣金（元）">{row.commission}</Stat>
          <Stat label="执行情况">{row.status}</Stat>
        </dl>
      </details>)}
    </div>
    {d.limited?.map(([symbol,remaining,request,cap,before,price])=>{
      const missing=d.shortfalls.find(row=>row[0]===symbol)?.[1]??0;
      return <p key={symbol} className="footnote">
      {symbol} 计划{request>0?"买入":"卖出"} {number(Math.abs(request),0)} 份。
      {before===null?"前日成交额缺失，未成交。":"前日成交额 "+number(before)+" 元 × "+p.liquidityPct+"% ÷ 前收 "+number(price,3)+
        " 元，按整手最多 "+number(cap,0)+" 份，限量减少 "+number(Math.abs(remaining),0)+" 份。"}
      {missing?"现金不足再减少 "+number(missing,0)+" 份。":""}
      模拟成交 {number(Math.abs(request-remaining)-missing,0)} 份。
    </p>;})}
    <p className="footnote">本次买入用款 ¥{number(d.spent)}，调仓后现金 ¥{number(d.cash)}。
      全区间 {s.decisions} 次调仓检查，模拟成交 {s.trades} 笔。期末可用现金 ¥{number(s.cash)}，应收分红 ¥{number(s.receivable)}。</p>
  </section>;
}

export const Reference = memo(function Reference({data}:{data:LabData}) {
  const [period,pick]=useState<"36"|"60">("60");
  const [charge,setCost]=useState<"standard"|"stress">("standard");
  const ref=data.durability[charge], sample=ref.entries[period], r=ref.drawdowns.relative.longest;
  const years=ref.concentration.relative;
  return <details className="panel lab-reference">
    <summary><span>独立复核 · 逐月从空仓开始</span><ChevronDown/></summary>
    <div className="stack">
      <p className="muted">固定研究，数据截至 {data.origin}。每月用新的 20 万元分别建仓，固定仓位，月度调仓，卖款当日可用。
        这里的参数独立于页面上方的自选回测。</p>
      <div className="row-between wrap">
        <Segments label="独立持有期限" items={[["36","持有三年"],["60","持有五年"]]} value={period} set={pick}/>
        <Segments label="独立复核成本" items={[["standard","常规费用"],["stress","压力费用"]]} value={charge} set={setCost}/>
      </div>
      <div className="table-scroll"><table className="clean-table numeric compact">
        <thead><tr><th>组合</th><th>年化中位数</th><th>最差一成年化均值</th><th>最低年化</th><th>最差起点</th><th>亏损窗口</th></tr></thead>
        <tbody>{(["base","cross"] as const).map(m=><tr key={m}>
          <td>{mixes[m]}</td><td>{change(sample[m].median_pct)}</td><td>{change(sample[m].tail_pct)}</td>
          <td>{change(sample[m].worst_pct)}</td><td>{sample[m].worst_start}</td><td>{sample[m].losses} / {sample.count}</td></tr>)}</tbody>
      </table></div>
      <p className="footnote">跨市场年化更高的窗口有 {sample.wins} / {sample.count} 个，同时回撤未加深的有 {sample.joint} 个。
        从最早起点取互不重叠的窗口，仅 {sample.nonoverlap.wins} / {sample.nonoverlap.count} 个领先。
        {sample.worst_start} 至 {sample.worst_end} 的年化差最低，为 {change(sample.worst_points," 个百分点")}。</p>
      <p className="footnote">连续持有的净值比曾从 {r.peak} 到 {r.recovered} 用 {r.days} 个自然日才回到前高。
        在 2015 至 2025 的完整年份中，{years.top_years.join("、")} 年贡献正对数超额的 {fmt(years.share_pct)}。
        事后剔除这两年，净值比的复合年增长从 {fmt(years.geometric_pct)} 降至 {fmt(years.remaining_pct)}。</p>
      <p className="footnote">常规每边佣金和滑点各 2.5 bp，压力分别为 5 和 10 bp，最低佣金 5 元。开盘成交受流动性约束，样本重叠，无法推算未来胜率。</p>
    </div>
  </details>;
});

export function Method({data,p}:{data:LabData;p:Scenario}) {
  return <details className="panel lab-reference">
    <summary><span>回测口径与数据版本</span><ChevronDown/></summary>
    <div className="stack footnote">
      <p>首月及之后每月或季度首个交易日按前收净值和收盘价算出目标，以 100 份为一手，实际开盘价计滑点并按可用资金缩量。
        先卖后买，同方向按沪深300、标普500、黄金、国债依次执行。现金不计息，除息确认应收，到账后才可用。
        “仅用前收现金”再排除当天到账分红和卖款，不对未成交的部分追补。账户不借款、不做空。</p>
      <p>选定首月以本金建仓，次月起每月首个交易日开盘前将追加款加入现金和目标资产基数。按前收单位净值增加份额，入金不计作收益。
        季度调仓时，非调仓月的追加款持有为现金。资金加权年化（XIRR）按首笔及每次入金日至期末的实际天数、每年 365 天计算，首笔投入不足一年不年化。</p>
      {p.region?<p>两地分配仅比较股票内部的比例。持有沪深300 和标普500 的份额按前一交易日的信息决定，标普500 使用境内人民币报价。
        数据预热完成前，以及两只基金波动率之和为零时，两地目标均为 20%。不套用波动预算，不调整黄金和国债的目标。与常规回测及登记后的 AI 观察分别计算。</p>:
        <p>固定仓位为选定组合的原始比例。AI 与近月方式按波动目标 {p.budgetPct}% 除以对应预测，取不超过 100% 的比例投入，剩余持有现金。
        AI 训练不足时两种方式均维持固定仓位。季度调仓只查看调仓时点的预测，不在季中改仓。</p>}
      {p.mix==="custom"&&<p>自定配比在本机按所选权重逐月重训岭回归，预测下月波动，高波动时可收缩仓位。模型不预测涨跌。
        自定配比只用于历史回测，不修改「AI 观察」中已登记的组合。</p>}
      <p>净值与回撤按时间加权，年化按建仓前一交易日收盘至截止日的自然日复合计算，不足 365 日不年化。夏普和波动率基于每日净值，按 252 个交易日折算。
        所有数据均为历史研究，已用于模型设计，含事后选择偏差。不开通券商交易，不会向登记后观察写入模拟结果。</p>
      <p>历史回测采用东方财富不复权日线及分红记录。新增收盘与同花顺扶摇核对，补录来源见年化研究。513500 在 2022-03-29 停牌并按 1 比 2 折算，2026-12-01 延迟开盘，
        当日不能按开盘价模拟该腿。跨境 ETF 有溢价与汇率风险。{data.origin} 之后仅接续已核验的收盘日，开盘证据缺失时跳过对应交易。</p>
      <p>量价摘要 <code>{data.prices_hash}</code></p><p>公司行动及日线摘要 <code>{data.data_hash}</code></p>
      <p>AI 规则摘要 <code>{data.risk.protocol}</code></p>
      {p.region&&<p>两地分配规则摘要 <code>{REGION_PROTOCOL}</code></p>}
    </div>
  </details>;
}
