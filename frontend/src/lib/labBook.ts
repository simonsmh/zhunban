import {
  EQUITY, FLOW, INVESTED, PROFIT, modelRows, replayLab, symbols, validParams, validateLab,
  type Forecast, type LabData, type LabRun, type Scenario,
} from "./lab";
import { orders } from "./liquidity";
import { REGION_PROTOCOL, regionalSignals } from "./regions";

export function bookRecords(data:LabData, run:LabRun) {
  const within=(r:{date:string})=>r.date>=run.stats.start&&r.date<=run.stats.end;
  const regional=run.params.region?regionalSignals(data).filter(within):null;
  const records=regional?[]:modelRows(data,run.params).filter(within);
  return {regional,records};
}

// Keep the original schema and field order so existing downloadable books remain reproducible.
export function exportBook(data:LabData, run:LabRun) {
  const p=run.params;
  const {regional,records}=bookRecords(data,run);
  return {schema:p.liquidityPct?"zhunban.liquidity.book.v1":regional?"zhunban.region.book.v1":p.mix==="custom"?"zhunban.lab.book.v3":"zhunban.lab.book.v2",through:data.through,data_hash:data.data_hash,
    ...(p.liquidityPct?{turnover_hash:data.turnover_hash??null,orders:orders(data,run),
      limited_fields:["symbol","unfilled","requested","cap","prior_amount","prior_price"]}:{}),
    ...(p.mix==="custom"||regional||p.liquidityPct?{forecast_origin:"local_research",registered:false}:{}),
    ...(regional?{region_protocol:REGION_PROTOCOL}:{}),
    prices_hash:data.prices_hash,pair_hash:data.pair_hash,protocol:data.risk.protocol,symbols,forecasts:regional??records,
    daily_fields:["date","nav","cash","receivable",...symbols,"contribution","invested","equity","profit"],
    effects_pp:[...symbols,"costs"],trade_fields:["date","symbol","units","open","fill","commission"],...run};
}

export class BookProblem extends Error {}
const object = (v:unknown): v is Record<string,unknown> =>
  v!==null && typeof v==="object" && !Array.isArray(v);
const digest = (v:unknown)=>typeof v==="string" && /^[\da-f]{64}$/.test(v);
const parameters = new Set([
  "mix","model","region","weights","capital","monthlyContribution","start","end",
  "commissionBp","minimum","slippageBp","budgetPct","funding","frequency","liquidityPct"
]);
const schemas = new Set(["zhunban.lab.book.v2","zhunban.lab.book.v3","zhunban.region.book.v1","zhunban.liquidity.book.v1"]);

// Descend only as far as our freshly generated ledger, never follow keys from an untrusted file.
// Use exact comparisons, including nulls, row order, positions and cash.
function equal(fresh:unknown, file:unknown):boolean {
  if (fresh===file) return true;
  if (Array.isArray(fresh)) return Array.isArray(file) && fresh.length===file.length &&
    fresh.every((v,i)=>equal(v,file[i]));
  if (!object(fresh) || !object(file)) return false;
  const keys=Object.keys(fresh);
  return keys.length===Object.keys(file).length && keys.every(k=>Object.hasOwn(file,k)&&equal(fresh[k],file[k]));
}

function atClose(data:LabData, day:string):LabData {
  if (day===data.through) return data;
  const index=data.closes.findIndex(([d])=>d===day);
  if (index<1 || day<data.origin) throw new BookProblem("当前行情没有覆盖这份账本的来源日期。");
  // The previous month's realized volatility is published only when the next month starts.
  // It is never used when reconstructing that month's investment decision.
  const entries=data.entries.filter(e=>e.index<=index);
  function cut(model:{records:Forecast[]}) {
    const rows=model.records.slice(0,entries.length);
    rows[rows.length-1]={...rows[rows.length-1],realized_pct:null};
    return {records:rows};
  }
  const {base,cross}=data.risk.models;
  return {...data,through:day,closes:data.closes.slice(0,index+1),entries,
    risk:{...data.risk,models:{base:cut(base),cross:cut(cross)}}};
}

const sections:Record<string,string>={
  daily:"每日净值和持仓",trades:"逐笔成交",orders:"委托",forecasts:"逐月预测",decisions:"调仓记录",
  stats:"统计结果",participation:"成交占比",episodes:"回撤区间",drawdown:"每日回撤",
  pnl:"分项损益",effects:"收益归因",protocol:"模型版本",region_protocol:"两地分配版本",
  data_hash:"日线摘要",prices_hash:"量价摘要",pair_hash:"跨市场摘要",turnover_hash:"成交额摘要",
};

// ECMAScript math functions such as exponentiation can differ by a few ULPs
// across browser engines. This tolerance never applies to the actual ledger.
const derived=new Set(["annual_pct","xirr_pct","volatility_pct","sharpe"]);
function matchStats(fresh:unknown, file:unknown) {
  if (!object(fresh) || !object(file) || Object.keys(fresh).length!==Object.keys(file).length) return false;
  return Object.entries(fresh).every(([k,a])=>{
    const b=file[k];
    return Object.hasOwn(file,k) && (equal(a,b) ||
      (derived.has(k) && typeof a==="number" && typeof b==="number" && Math.abs(a-b)<=1e-10));
  });
}

function matchBook(input:Record<string,unknown>, original:LabData, run:LabRun, current:boolean) {
  const proof=exportBook(original,run);
  if (Object.keys(proof).length!==Object.keys(input).length)
    throw new BookProblem("字段与完整账本不一致。请使用导出的原始 JSON。");
  for (const [key,value] of Object.entries(proof)) {
    if (!Object.hasOwn(input,key)) throw new BookProblem("账本缺少必要字段，无法核对。");
    const entry=input[key];
    // Only the latest rolling source digests are published. A historical replay can
    // check the whole ledger and frozen price basis, but cannot attest to an older digest.
    if (!current && (key==="data_hash" || key==="pair_hash" || key==="turnover_hash")) {
      if (entry===null && (key==="turnover_hash" || (key==="pair_hash" && original.through===original.origin))) continue;
      if (digest(entry) && !(key==="pair_hash" && original.through===original.origin)) continue;
    }
    if (!(key==="stats"?matchStats(value,entry):equal(value,entry))) {
      const i=Array.isArray(value) && Array.isArray(entry)?value.findIndex((v,j)=>!equal(v,entry[j])):-1;
      const where=i>=0?"第 "+(i+1)+" 行":"";
      throw new BookProblem((sections[key]??"账本格式")+where+"与复算不一致，未载入。请核对文件、行情版本和规则。");
    }
  }
}

export function continuedLedger(old:LabRun, full:LabRun) {
  const prefix=old.daily.length;
  for (const key of ["daily","trades","decisions","participation","drawdown"] as const) {
    if (!equal(old[key],full[key].slice(0,old[key].length))) {
      throw new BookProblem("续算改变了已有记录，已停止。");
    }
  }
  const anchor=old.daily[prefix-1], last=full.daily.at(-1)!;
  let peak=anchor[1], worst=0;
  const days=full.daily.slice(prefix).map(row=>{
    peak=Math.max(peak,row[1]);
    const dd=row[1]/peak-1;
    const drawdown=dd < -8*Number.EPSILON ? 100*dd : 0;
    worst=Math.min(worst,drawdown);
    return {date:row[0],nav:row[1],equity:row[EQUITY],flow:row[FLOW],added:row[INVESTED]-anchor[INVESTED],
      profit:row[PROFIT]-anchor[PROFIT],return_pct:100*(row[1]/anchor[1]-1),drawdown_pct:drawdown};
  });
  const additional=last[INVESTED]-anchor[INVESTED];
  if (additional!==days.reduce((s,r)=>s+r.flow,0)) throw new BookProblem("追加金额不吻合，已停止。");
  return {days,sessions:days.length,trades:full.trades.length-old.trades.length,added:additional,
    profit:last[PROFIT]-anchor[PROFIT],return_pct:100*(last[1]/anchor[1]-1),drawdown_pct:worst};
}

export function reviewBook(data:LabData, months:string[], input:unknown) {
  if (!object(input) || typeof input.schema!=="string" || !schemas.has(input.schema) ||
      !object(input.params) || typeof input.through!=="string")
    throw new BookProblem("请选择组合回测导出的完整账本 JSON。AI 登记和 CSV 明细不能作为账本载入。");
  const through=input.through;
  if (through>data.through) throw new BookProblem("账本来源晚于当前行情。请在更新后的工作台复核。");
  const current=through===data.through;
  const base=atClose(data,through);
  const dates=current?months:validateLab(base);
  const p=input.params as Scenario;
  if (Object.keys(p).some(k=>!parameters.has(k)) || !validParams(p,dates) ||
      (p.mix!=="custom"&&p.weights!==undefined) || p.liquidityPct===0 ||
      (p.liquidityPct && !data.entries.every(e=>e.prior_amount)))
    throw new BookProblem("回测参数或成交额数据不完整，无法载入。");
  const old=replayLab(base,p,dates);
  matchBook(input,base,old,current);
  // Always recompute the entire path from its original prior close. Starting a new account
  // at the checkpoint would lose lots, receivables, split adjustments and the deposit calendar.
  const next={...p,end:months.at(-1)!};
  const full=old.stats.end===data.through?old:replayLab(data,next,months);
  const delta=continuedLedger(old,full);
  const restoreEnd=data.closes[(data.entries[months.indexOf(p.end)+1]?.index??data.closes.length)-1][0];
  return {current,through,original:old.stats,params:p,updated:next,latest:full.stats,delta,
    exactRange:restoreEnd===old.stats.end};
}
export type ReviewedBook=ReturnType<typeof reviewBook>;
