"use client";

import { useDeferredValue, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Heading, Message, Refresh, Segments, SeriesChart } from "@/components/Investing";
import { costLabels, Exports, freqLabels, Parameters, planName } from "@/components/LabControls";
import { Allocation, change, Comparisons, Costs, Ledger, Method, Reference, RiskEvidence } from "@/components/LabEvidence";
import { LossHelp, YieldHelp } from "@/components/MetricHelp";
import DrawdownChart from "@/components/DrawdownChart";
import { RegionalComparison, RegionalEvidence, RegionLink, regionOptions, showLab, useRegionalView } from "@/components/LabRegions";
import LabReview, {type Receipt} from "@/components/LabReview";
import type { Region } from "@/lib/regions";
import WeightEditor from "@/components/LabWeights";
import Cohorts from "@/components/LabCohorts";
import Liquidity, { showLiquidity } from "@/components/LabLiquidity";
import Paper from "@/components/LabPaper";
import LabInputs from "@/components/LabInputs";
import StrategyHelp from "@/components/LabStrategyHelp";
import LabDifference from "@/components/LabDifference";
import LabSections, { locateSection } from "@/components/LabSections";
import { useResource, useView } from "@/lib/resource";
import { number, percent, type Point } from "@/lib/investing";
import { defaults, regionalDefaults, EQUITY, INVESTED, funds, fundColors, holdingWindows, labOption, validateLab, validParams,
  type LabData, type LabResponse, type LabRun, type Mix, type Model, type Scenario } from "@/lib/lab";

const modelOptions = [["off","固定仓位"],["ai","AI 控仓"],["naive","近月控仓"]] as const;
const mixOptions = [["base","股债金均衡"],["cross","跨市场分散"]] as const;
const displays = [["nav","净值"],["dd","回撤"],["cash","现金"],["assets","资产"]] as const;
const durations = [["12","一年"],["36","三年"],["60","五年"]] as const;
type Display = (typeof displays)[number][0];
const chartPoints=(run:LabRun,mode:string):Point[]=>mode==="dd"?run.drawdown:run.daily.map(row=>
  [row[0],mode==="cash"?row[2]*100/row[EQUITY]:mode==="assets"?row[EQUITY]/10000:row[1]]);

const code=({params}: {params:Scenario})=>params.region??params.mix+"-"+params.model;

// The headline results, chart and allocation belong to the same render.
// Only defer lower sections that include the remaining comparison ledgers.
function Analysis({run,other,children}: {run:LabRun;other:LabRun;children:ReactNode}) {
  const view=useMemo(()=>({run,other,children}),[run,other,children]);
  const displayed=useDeferredValue(view);
  // Making an active row inert would drop keyboard focus on each selection.
  const [within,focus]=useState(false);
  const busy=!within && (run!==displayed.run || other!==displayed.other);
  return <div className="stack lab-analysis" aria-busy={busy} inert={busy}
    onFocusCapture={()=>focus(true)}
    onBlurCapture={e=>{if (!e.currentTarget.contains(e.relatedTarget)) focus(false);}}>
    {busy?displayed.children:children}
  </div>;
}

function History({run,other,mode,changeMode}:{run:LabRun;other:LabRun;mode:Display;changeMode:(mode:Display)=>void}) {
  const points=useMemo(()=>chartPoints(run,mode),[run,mode]);
  const comparison=useMemo(()=>mode==="assets"?
    run.daily.map((row):Point=>[row[0],row[INVESTED]/10000]):chartPoints(other,mode),[run,other,mode]);
  const p=run.params;
  const title=mode==="nav"?"组合净值":mode==="dd"?"历史回撤":mode==="assets"?"资产与投入":"现金占比";
  const subtitle=mode==="nav"?p.monthlyContribution?"以建仓前收净值 1 为起点，追加资金不计收益。":"以建仓前一交易日的净值 1 为起点。":mode==="dd"?
    "两条线各自对比历次收盘高点，放大后仍沿用原区间高点。":mode==="assets"?"收盘总资产与累计入金的差额为扣费盈亏。":"可用现金占收盘总资产的比例，不含应收分红。";
  return <section className="panel chart-panel">
    <div className="row-between wrap"><h2>{title}</h2>
      <Segments label="组合图表" value={mode} set={changeMode} items={displays}/></div>
    <div className="legend"><span>{mode==="assets"?"收盘总资产":planName(p)}</span><span>{mode==="assets"?"累计投入":planName(other.params)}</span></div>
    {mode==="dd"?<DrawdownChart key={planName(p)+p.start+p.end} stats={run.stats} ledger={run.daily}
      points={points} comparison={comparison} label={title}/>:
      <SeriesChart key={mode+planName(p)+p.start+p.end} points={points} comparison={comparison} label={title+"，方向键查看每日明细"}
        compareLabel={mode==="assets"?"累计投入":"对照"} axis digits={mode==="nav"?3:mode==="assets"?2:1} unit={mode==="nav"?"":mode==="assets"?"万":"%"}/>}
    <p className="chart-caption">{mode!=="dd"&&<>{run.stats.start} 至 {run.stats.end} · {number(run.stats.sessions,0)} 个交易日。</>}{subtitle}</p>
  </section>;
}

function KPIs({run,other,seeLoss}:{run:LabRun;other:LabRun;seeLoss:()=>void}) {
  const s=run.stats,c=other.stats,annual=s.annual_pct!==null;
  return <section className="strip performance lab-kpis" data-large={Math.max(s.ending_value,Math.abs(s.profit))>=1000000} aria-label="组合回测结果" aria-live="polite">
    <div><span>期末资产（元）</span><b>{number(s.ending_value)}</b>
      <small>投入 {number(s.invested,0)}</small></div>
    <div><span>扣费盈亏（元）</span><b>{change(s.profit,"")}</b>
      <small>对照 {(c.profit>0?"+":"")+number(c.profit)}</small></div>
    <div><YieldHelp stats={s} deposits={s.contributions>0}/>
      <b>{change(s.annual_pct??s.return_pct)}</b><small>{annual?"对照 "+percent(c.annual_pct):"不足一年不年化"}</small></div>
    <div><LossHelp stats={s} inspect={seeLoss}/><b>{change(s.drawdown_pct)}</b><small>对照 {percent(c.drawdown_pct)}</small></div>
  </section>;
}

function ExecutionNote({run,other,canLimit}:{run:LabRun;other:LabRun;canLimit:boolean}) {
  const notes=[run,other].map(({stats:s},i)=>{
    const label=i?"对照方案":"当前方案";
    const missing=s.missing_prior?label+"有 "+s.missing_prior+" 笔缺少前日成交额，已跳过。":"";
    if (!s.trades) {
      const why=(s.blocked?"有 "+s.blocked+" 笔受开盘限制。":"")+
        (s.liquidity_shortfalls?s.liquidity_shortfalls+" 笔因成交额限制跳过。":"");
      return label+"未成交，全程持有现金。"+(why||"目标或可用资金不足以买入一手。")+missing;
    }
    if (s.participation_pct!==null && s.participation_pct>100) return missing+label+"在 "+s.day+" 的 "+s.fund+
      " 模拟成交额达全天的 "+number(s.participation_pct)+"%。按当日行情，足额成交假设无法成立。";
    if (s.above_five) return missing+label+"有 "+s.above_five+" 笔超过全天成交额的 5%，最高为 "+
      s.day+" 的 "+s.fund+"（"+number(s.participation_pct)+"%）。开盘未必能足额成交。";
    return missing;
  }).filter(Boolean);
  return notes.length?<div className="warning lab-alert" role="status">
    <div>{notes.map(note=><p key={note}>{note}</p>)}</div>
    {canLimit&&[run,other].some(({stats:s})=>s.above_five||s.liquidity_shortfalls)&&<button type="button" className="text-btn" onClick={showLiquidity}>查看成交额压力测试</button>}
  </div>:null;
}

function CashFlows({run}:{run:LabRun}) {
  const s=run.stats,p=run.params;
  return <section className="panel lab-savings">
    <dl>
      <div><dt>资金加权年化</dt><dd>{change(s.xirr_pct)}</dd></div>
      <div><dt>年化波动率</dt><dd>{s.volatility_pct===null?"—":number(s.volatility_pct)+"%"}</dd></div>
      <div><dt>最长回撤期</dt><dd>{number(s.longest?.days??0,0)} 天</dd></div>
      <div><dt>交易成本（元）</dt><dd>{number(s.commission+s.slippage)}</dd></div>
    </dl>
    <p className="footnote">累计投入 {number(s.invested,0)} 元。{s.worst_gap_day?
      "有 "+number(s.below_cost_days,0)+" 个交易日收盘资产低于累计投入，"+s.worst_gap_day+" 缺口最大，低了 "+number(s.worst_gap)+" 元。":
      "区间内收盘资产未低于累计投入。"}{p.monthlyContribution?
      "次月起每月追加 "+number(p.monthlyContribution,0)+" 元，共 "+s.contributions+" 次。":
      "本金一次投入，期间未追加。"}
      资金加权年化按每笔资金实际投入的天数计算（XIRR），投入不足一年留空。顶部收益与回撤按净值计算，剔除追加款的影响。</p>
  </section>;
}

function Holding({data,run,other,complete}:{data:LabData;run:LabRun;other:LabRun;complete:number}) {
  const scope=run.params.start+run.params.end;
  const [choice,select]=useState<{scope:string;term:(typeof durations)[number][0]}|null>(null);
  const duration=choice?.scope===scope?choice.term:complete>=60?"60":complete>=36?"36":"12";
  const size=Number(duration);
  const paths=useMemo(()=>holdingWindows(run,data,size),[run,data,size]);
  const reference=useMemo(()=>holdingWindows(other,data,size),[other,data,size]);
  const ordered=paths.slice().sort((a,b)=>a.annual-b.annual);
  const n=ordered.length;
  const median=n>0?(ordered[Math.floor(n/2)].annual+ordered[Math.floor((n-1)/2)].annual)/2:null;
  const wins=paths.filter((v,i)=>v.annual>reference[i].annual+1e-10).length;
  const independent=paths.filter((_,i)=>i%size===0);
  const lead=independent.filter((v,i)=>v.annual>reference[i*size].annual+1e-10).length;
  const s=run.stats;
  return <div className="split-panels lab-holding" id="lab-holding" tabIndex={-1} role="region" aria-label="持有风险">
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>连续持有</h2>
        <Segments label="滚动持有期" value={duration} set={term=>select({scope,term})} items={durations}/></div>
      {n>0?<><dl className="stat-list">
        <div><dt>滚动年化中位数</dt><dd>{change(median)}</dd></div>
        <div><dt>最低年化</dt><dd>{change(ordered[0].annual)}</dd></div>
        <div><dt>亏损窗口</dt><dd>{paths.filter(v=>v.cumulative<0).length} / {n}</dd></div>
        <div><dt>跑赢对照 · 全部窗口</dt><dd>{wins} / {n}</dd></div>
        <div><dt>跑赢对照 · 互不重叠</dt><dd>{lead} / {independent.length}</dd></div>
      </dl>
      <p className="footnote">年化最低的一段为 {ordered[0].start} 至 {ordered[0].end}，其间最大回撤 {percent(ordered[0].drawdown)}。
        从当前账本每月截取 {size} 个完整月，保留原有持仓，末月需有下月记录确认。非重叠样本从首月依次截取，不能视为未来胜率。</p></>:
        <Message text={"可用完整月份不足 "+size+" 个月，请缩短持有期或扩大回测区间。"}/>}
    </section>
    <section className="panel list-panel">
      <div className="row-between wrap"><h2>回到前高要多久</h2><small className="muted">自然日</small></div>
      {s.longest?<><div className="table-scroll"><table className="clean-table numeric compact">
        <thead><tr><th>前高日</th><th>最大跌幅</th><th>收复日</th><th>历时</th></tr></thead>
        <tbody>{run.episodes.slice().sort((a,b)=>b.days-a.days).slice(0,4).map(e=>
          <tr key={e.peak}><td>{e.peak}</td><td>{change(e.depth_pct)}</td><td>{e.recovered?e.end:"尚未收复"}</td><td>{e.days} 天</td></tr>)}</tbody>
      </table></div>
      <p className="footnote">按历时从长到短列出。最深回撤从 {s.drawdown_peak} 至 {s.drawdown_bottom}。
        截至 {s.end}，净值{!s.underwater_days?"已回到前高。":"距上次高点 "+s.underwater_days+" 天，仍低 "+number(-s.current_drawdown_pct)+"%。"}</p></>:
        <Message text="所选区间没有发生回撤。"/>}
    </section>
  </div>;
}

function Annual({run,other}:{run:LabRun;other:LabRun}) {
  const rows=Object.entries(run.stats.yearly).reverse();
  const scale=Math.max(.01,...rows.map(([,n])=>Math.abs(n)));
  return <details className="panel lab-reference">
    <summary><span>逐年收益 · {rows.length} 个自然年</span><ChevronDown/></summary>
    <div className="table-scroll"><table className="clean-table numeric">
      <thead><tr><th>年份</th><th>年度表现</th><th>当前方案</th><th>对照</th><th>收益差（百分点）</th></tr></thead>
      <tbody>{rows.map(([year,n])=>{
        const c=other.stats.yearly[year];
        return <tr key={year}><td>{year}</td><td><span className="lab-year">
          <i style={{width:Math.abs(n)/scale*50+"%",left:(n>=0?50:50+n/scale*50)+"%",background:n>=0?"var(--red)":"var(--green)"}}/>
        </span></td><td>{change(n)}</td><td>{change(c)}</td><td>{change(n-c,"")}</td></tr>;
      })}</tbody></table></div>
    <p className="footnote">沿用同一账户的期初持仓和现金。首尾年份仅按选定交易日计算，未折算为整年。</p>
  </details>;
}

function Workspace({data,months,notice,response,regional,switching,experiment}:{experiment?:ReactNode;data:LabData;months:string[];notice?:string|null;response:LabResponse;regional:boolean;switching:boolean}) {
  const initial=regional?regionalDefaults(data):defaults(data);
  const [requested,apply]=useView<Scenario>(regional?"region-params":"lab-params",initial);
  const p=validParams(requested,months)?requested:initial;
  const [compare,setCompare]=useView(regional?"region-reference":"lab-reference","");
  const [mode,changeMode]=useView<Display>(regional?"region-chart":"lab-chart","nav");
  const [,applyOther]=useView<Scenario>(regional?"lab-params":"region-params",initial);
  const [,compareOther]=useView(regional?"lab-reference":"region-reference","");
  const [receipt,rememberReceipt]=useView<Receipt|null>("lab-review",null);
  const [prior,remember]=useState<{params:Scenario;compare:string;duration:36|60;selected:string}|null>(null);
  const [restore,reopen]=useState<{duration:36|60;selected:string}|null>(null);
  function moveTo(id:string) {
    requestAnimationFrame(()=>locateSection(id));
  }
  const [ledgerDate,inspect]=useState("");
  const trigger=useRef<HTMLButtonElement>(null);
  function loadBook(next:Receipt) {
    const target=!!next.params.region;
    rememberReceipt(next);
    if (target!==regional) {
      applyOther(next.params); compareOther(""); showLab(target);
    } else {
      remember(null); reopen(null); inspect(""); setCompare("");
      apply(next.params); moveTo("lab-start");
    }
  }
  const canLimit=data.entries.every(e=>e.prior_amount);
  const {mix,model,start,end,capital,monthlyContribution,frequency,funding,commissionBp,slippageBp,minimum,budgetPct,weights,liquidityPct}=p;
  const settings=useMemo(()=>({start,end,capital,monthlyContribution,frequency,funding,commissionBp,slippageBp,minimum,budgetPct,
    ...(liquidityPct?{liquidityPct}:{})}),
    [start,end,capital,monthlyContribution,frequency,funding,commissionBp,slippageBp,minimum,budgetPct,liquidityPct]);
  const standard=useMemo(()=>regional?
    regionOptions.map(([region])=>labOption(data,{...settings,mix:"cross",model:"off",region},months)):
    mixOptions.flatMap(([m])=>modelOptions.map(([method])=>labOption(data,{...settings,mix:m,model:method},months))),
    [data,months,settings,regional]);
  const books=useMemo(()=>weights?[...standard,...modelOptions.map(([method])=>
    labOption(data,{...settings,mix:"custom",model:method,weights},months))]:standard,[data,months,settings,standard,weights]);
  const current=books.find(b=>b.params.mix===mix&&b.params.model===model&&b.params.region===p.region)!;
  const run=current.read();
  const autoMix=model!=="off"?mix:mix==="cross"?"base":"cross";
  const auto=regional?books[p.region==="fixed"?1:0]:books.find(b=>b.params.mix===autoMix&&b.params.model==="off")!;
  const selected=books.find(b=>b!==current&&code(b)===compare);
  const other=(selected||auto).read();
  const completeMonths = Math.min(months.length-1,months.indexOf(end)+1) - months.indexOf(start);
  function swap() {
    setCompare(code(run));
    // Retain the editable custom weights even if the reference is a standard mix.
    apply({...p, mix:other.params.mix, model:other.params.model, region:other.params.region});
  }
  function choose(next:Mix,method:Model) {
    if (compare===next+"-"+method) setCompare("");
    apply({...p,mix:next,model:method});
  }
  function allocate(region:Region) {
    if (compare===region) setCompare("");
    apply({...p,region});
  }
  function update(next:Scenario) {
    if ((weights&&!next.weights) || compare===next.mix+"-"+next.model) setCompare("");
    apply(next);
  }
  const comparison=<label className="lab-benchmark">对照<select aria-label="对照方案" value={selected?compare:""} onChange={e=>setCompare(e.target.value)}>
    <option value="">自动 · {planName(auto.params)}</option>
    {books.filter(b=>b!==current).map(b=><option key={code(b)} value={code(b)}>{planName(b.params)}</option>)}
  </select></label>;
  const first=data.risk.models.base.records.find(m=>m.forecast_pct!==null)!.date.slice(0,7);
  return <div className="stack lab" id="lab-start" tabIndex={-1}>
    <Heading title={regional?"两地分配":"组合回测"} subtitle={<>模拟至 <time>{run.stats.end}</time></>}>
      <div className="tools lab-tools">
        <RegionLink active={regional}/>
        <Parameters trigger={trigger} p={p} data={data} months={months} apply={update} resetComparison={()=>setCompare("")}/>
        <LabReview key={data.through+data.data_hash} data={data} months={months} apply={loadBook}/>
        <Exports data={data} run={run} books={books}/>
      </div>
    </Heading>
    {experiment}
    {notice&&<div role="status" className="warning">{notice}</div>}
    {receipt?.params===p&&receipt.through===data.through&&
      <div className="row-between wrap lab-return lab-reviewed" role="status">
        <span>{receipt.text}</span>
        <button type="button" className="text-btn" onClick={()=>rememberReceipt(null)}>收起</button>
      </div>}
    {prior&&<div className="row-between wrap lab-return"><span>正在查看逐月建仓中的一段回测</span>
      <button className="text-btn" type="button" onClick={()=>{
        apply(prior.params); setCompare(prior.compare); reopen({duration:prior.duration,selected:prior.selected}); remember(null);moveTo("lab-cohorts");
      }}>返回逐月对照</button>
    </div>}
    <section className="panel lab-setup" aria-label="回测设置">
      <div className="lab-choices">
        <LabInputs p={p} first={first} months={months} apply={update} customize={()=>trigger.current?.click()}/>
        <div className="lab-controls">
          {p.region?<div className="lab-choice">
            <span>两地股票分配</span>
            <div className="lab-methods">
              <Segments value={p.region} set={allocate} label="两地股票分配" items={regionOptions}/>
              <StrategyHelp run={run}/>
            </div>
          </div>:<>
            <div className="lab-choice">
              <span>资产组合</span>
              <div className="lab-mixes">
                <Segments value={mix} set={m=>choose(m,model)} label="资产组合" items={mixOptions}/>
                <WeightEditor p={p} apply={update}/>
              </div>
            </div>
            <div className="lab-choice">
              <span>控仓方式</span>
              <div className="lab-methods">
                <Segments value={model} set={m=>choose(mix,m)} label="控仓方式" items={modelOptions}/>
                <StrategyHelp run={run}/>
              </div>
            </div>
          </>}
        </div>
      </div>
      <div className="lab-assumptions">
        <div>
          <span>{monthlyContribution>0?"月投 "+number(monthlyContribution,0)+" 元 · ":""}{freqLabels[frequency]}调仓 · {costLabels[funding]}</span>
          <span>佣金万分之{commissionBp} · 最低 {minimum} 元 · 滑点万分之{slippageBp}</span>
          {liquidityPct?<button type="button" className="text-btn" onClick={showLiquidity}>
            前日限额 {liquidityPct}% · 限量 {run.stats.liquidity_shortfalls} 笔
          </button>:null}
        </div>
        {comparison}
      </div>
    </section>
    {weights&&<div className="lab-custom row-between wrap">
      <div><strong>{mix==="custom"?"自定配比":other.params.mix==="custom"?"对照配比":"自定配比（未选）"}</strong>{weights.map((n,i)=><span key={i}>
        <i style={{background:fundColors[i]}}/>{funds[i]} {n}%</span>)}</div>
    </div>}
    {regional&&<div className="region-rule">
      <strong>股票合计 40%</strong> · 沪深300 与标普500 各占 10% 至 30%，黄金与国债各占 30%。仅调整两地比例，未叠加总仓位控制。
    </div>}
    <ExecutionNote run={run} other={other} canLimit={canLimit}/>
    <div className="panel lab-outcome">
      <KPIs run={run} other={other} seeLoss={()=>{changeMode("dd");moveTo("lab-trend");}}/>
      <LabDifference run={run} other={other} swap={swap} canCompareStarts={completeMonths>36}
        data={data} basis={response.valuation?.["513500.SH"]}/>
    </div>
    <LabSections/>
    <div className="overview-grid research-grid lab-main" id="lab-trend" tabIndex={-1} role="region" aria-label="收益走势">
      <History run={run} other={other} mode={mode} changeMode={changeMode}/><Allocation data={data} run={run}/>
    </div>
    <CashFlows run={run}/>
    {!switching&&<Analysis run={run} other={other}>
    {regional?<RegionalComparison books={books.map(book=>book.read())} run={run} choose={allocate}/>:
      <Comparisons options={books} run={run} choose={choose}/>}
    {regional&&<RegionalEvidence data={data} run={run}/>}
    {canLimit&&<Liquidity data={data} months={months} run={run}
      select={limit=>apply({...p,liquidityPct:limit||undefined})}
      inspect={date=>{inspect(date);moveTo("lab-orders");}}/>}
    <Cohorts key={start+end+(prior?"inspect":"main")} data={data} months={months} p={run.params} other={other.params}
      initial={prior?undefined:restore??undefined} review={(row,duration)=>{
        remember({params:p,compare,duration,selected:row.start});apply({...p,start:row.start,end:row.end});moveTo("lab-start");
      }}/>
    <Holding data={data} run={run} other={other} complete={completeMonths}/>
    <Annual run={run} other={other}/>
    {!regional&&<RiskEvidence data={data} run={run}/>}
    <Paper response={response}/>
    <Ledger run={run} date={ledgerDate} setDate={inspect}/>
    <Costs run={run}/>
    {!regional&&<Reference data={data}/>}
    <Method data={data} p={p}/>
    </Analysis>}
  </div>;
}

export default function Lab({experiment}: {experiment?: ReactNode}) {
  const regional=useRegionalView();
  const switching=useDeferredValue(regional)!==regional;
  const {data,error,refresh,busy}=useResource<LabResponse>("/api/research/lab",300000);
  const study=data?.study;
  const months=useMemo(()=>{
    if (!study) return null;
    try { return validateLab(study); } catch { return null; }
  },[study]);
  // During a cold start the study and the verified registration are published
  // separately. A network can allow HTTP reads while blocking the live socket.
  const checking = data && (!study ? !data.error : !!data.observation_checking);
  useEffect(()=>{
    if (!checking || error) return;
    let delay = 1500;
    let cancelled = false;
    const check = async () => {
      if (!document.hidden && navigator.onLine) {
        await refresh();
        delay = Math.min(10000, delay * 2);
      }
      if (!cancelled) timer = window.setTimeout(check, document.hidden ? 10000 : delay);
    };
    let timer = window.setTimeout(check, delay);
    return ()=>{ cancelled = true; window.clearTimeout(timer); };
  },[checking,error,refresh]);
  if(data&&study&&months) return <Workspace experiment={experiment} key={regional?"region":"main"} regional={regional} switching={switching} response={data} data={study} months={months} notice={error??data?.error}/>;
  return <div className="stack lab">
    <Heading title={regional?"两地分配":"组合回测"}><Refresh run={refresh} busy={busy}/></Heading>
    {experiment}
    <section className="panel"><Message text={error||data?.error||(study?"回测数据未通过完整性核验":"正在核对日线、分红与逐月模型…")} action={refresh}/></section>
  </div>;
}
