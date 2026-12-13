// The lab is a read-only, in-memory ledger. Editing a parameter never sends an order or a request.
import { localRisk, PROTOCOL } from "./localRisk";
import type { EtfDisclosure } from "./investing";
import { pairRisk, regionalSignals, type Region } from "./regions";

export type Preset = "base" | "cross";
export type Mix = Preset | "custom";
export type Model = "off" | "ai" | "naive";
export type Scenario = {
  mix: Mix; weights?: number[]; region?:Region; model: Model; start: string; end: string; capital: number; monthlyContribution: number;
  frequency: "monthly" | "quarterly"; funding: "open" | "prefunded";
  commissionBp: number; slippageBp: number; minimum: number; budgetPct: number; liquidityPct?: number;
};
export type Forecast = {
  date: string; signal: string; train_count: number; train_start: string | null; train_end: string | null;
  forecast_pct: number | null; naive_pct: number | null; realized_pct: number | null;
  intercept_pct: number | null; contributions_pp: number[] | null;
};
type Tail = {mean_pct: number; median_pct: number; worst_pct: number; worst_start: string; worst_end: string;
  tail_pct: number; losses: number};
type Windows = {
  count: number; first: string; last: string; wins: number; ties: number; underperform: number; joint: number;
  nonoverlap: {count: number; wins: number}; median_points: number; worst_points: number; worst_start: string;
  worst_end: string; base: Tail; cross: Tail;
};
type Drawdown = {peak: string; bottom: string; recovered: string | null; days: number; drawdown_pct: number; current_pct: number};
type LongTerm = {
  entries: Record<"36"|"60",Windows>; holding: Record<"36"|"60",Windows>;
  drawdowns: Record<Preset | "relative", {deepest: Drawdown; longest: Drawdown; open: Drawdown | null}>;
  concentration: Record<Preset | "relative", {top_years:number[]; share_pct:number; geometric_pct:number; remaining_pct:number}>;
};
export type LabData = {
  schema: string; through: string; origin: string; symbols: string[]; prices_hash: string; data_hash: string;
  pair_hash: string | null; closes: [string, number, number | null, number, number][];
  turnover_hash?: string | null;
  entries: {index: number; open: number[]; amount: (number | null)[]; prior_amount?: (number | null)[]; eligible: boolean[]}[];
  dividends: Record<string, [number,number,string][]>; split: string;
  risk: {models: Record<Preset, {records: Forecast[]}>; penalty:number; features:string[]; min_train: number; window: number; protocol: string};
  durability: {through: string; standard: LongTerm; stress: LongTerm};
};
type Arms<T> = Record<"fixed"|"ai"|"naive",T>;
type PublicRecord = {
  session:string; signal:string; recorded_at:string; partial:boolean; train_end:string; train_count:number;
  forecast_pct:number; naive_pct:number; scale:Arms<number>; targets:Arms<Record<string,number>>; hash:string;
};
type PaperRun = {
  cumulative_pct:number; annualized_pct:number|null; volatility_pct:number|null; max_drawdown_pct:number;
  ending_value:number; cash:number; commission:number; slippage:number; trades:number;
};
export type Observation = {
  schema:"zhunban.ai_shadow.v1"; hash:string; sessions:number; through:string; missed:string[]; skipped:string[];
  plan:{first:string; signal:string; registered_at:string; hash:string; capital:number; target_pct:number;
    model:{protocol:string}; prices_hash:string; window:string[]};
  records:PublicRecord[]; runs:Arms<PaperRun>;
  evaluation:{count:number; wins:number; ai:{mae_pp:number}|null; naive:{mae_pp:number}|null};
};
export type LabResponse = {
  study: LabData | null; error: string | null; observation?:Observation|null; observation_error?:string|null;
  observation_checking?: boolean;
  valuation?: Record<string, EtfDisclosure["basis"]>;
  evidence?:{session:string; domestic:string|null; cross:string|null; missed:boolean}|null;
};
export const mixes = {base:"股债金均衡", cross:"跨市场分散", custom:"自定配比"} as const;
export const methods = {off:"固定仓位", ai:"AI 控仓", naive:"近月控仓"} as const;
export const symbols = ["510300.SH", "513500.SH", "518880.SH", "511010.SH"];
export const funds = ["沪深300", "标普500", "黄金", "国债"];
export const fundColors = ["#254fd2","#7960ba","#b8750e","#00867c","#b5c0d1"];
export const weights = {base: [40,0,30,30], cross: [20,20,30,30]};
export const liquidityLevels = [0, 0.1, 1, 5];
const ids = [0,1,2,3];
const calendarDays = (a: string, b: string) => (Date.parse(b) - Date.parse(a)) / 86400000;
const assert = (ok: boolean) => { if (!ok) throw Error("未通过回测数据与账本核对"); };
const positive = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v > 0;

export function validWeights(values:unknown): values is number[] {
  return Array.isArray(values) && values.length===4 &&
    ids.every(i=>Number.isInteger(values[i]) && values[i]>=0 && values[i]<=100) &&
    values.reduce((total,n)=>total+n,0)===100;
}

export function mixWeights(p:Scenario) {
  return p.mix==="custom" ? p.weights! : weights[p.mix];
}

export function modelRows(data:LabData,p:Scenario) {
  return p.mix==="custom"?localRisk(data,mixWeights(p)):data.risk.models[p.mix].records;
}

export function defaults(data: LabData): Scenario {
  const start = data.risk.models.base.records.find(r => r.forecast_pct !== null)!.date.slice(0,7);
  return {mix:"cross", start, end:data.through.slice(0,7), capital:200000, monthlyContribution:0, funding:"prefunded", frequency:"monthly",
    commissionBp:2.5, slippageBp:2.5, minimum:5, model:"off", budgetPct:10};
}

export function regionalDefaults(data: LabData):Scenario {
  return {...defaults(data),region:"ai"};
}

export function validateLab(data: LabData) {
  const {entries,closes,risk} = data;
  assert(data.schema === "zhunban.lab.v1" && data.symbols.join() === symbols.join() &&
    data.through === closes.at(-1)?.[0] && entries.length > 0 && risk.min_train === 24 && risk.window === 60 &&
    risk.protocol === PROTOCOL && risk.penalty === .1 && risk.features.join() === "week,month,quarter,half_year");
  const dates: string[] = [];
  for (let i=0; i<closes.length; i++) {
    const [day,...prices] = closes[i];
    assert(prices.length === 4 && prices.every((v,j) => j === 1 && day === data.split ? v === null : positive(v)));
    if (!i) continue;
    const prior = closes[i-1][0];
    assert(day > prior);
    if (day.slice(0,7) === prior.slice(0,7)) continue;
    const m = dates.length;
    const e = entries[m];
    assert(e.index === i && e.open.length === 4 && e.open.every(positive) &&
      e.eligible.length === 4 && e.eligible.every(v => typeof v === "boolean") &&
      e.amount.length === 4 && e.amount.every(v => v === null || positive(v)));
    if (e.prior_amount !== undefined) {
      assert(e.prior_amount.length === 4 && e.prior_amount.every(v=>v===null || positive(v)));
    }
    for (const mix of [risk.models.base, risk.models.cross]) {
      const f = mix.records[m];
      assert(f.date === day && f.signal === prior && f.train_count <= risk.window);
      assert(f.forecast_pct === null ? f.train_count < risk.min_train :
        f.train_end === prior && f.train_count >= risk.min_train && Number.isFinite(f.forecast_pct) &&
        f.forecast_pct >= 0 && f.naive_pct !== null && f.naive_pct >= 0 && Number.isFinite(f.naive_pct));
    }
    dates.push(day.slice(0,7));
  }
  assert(dates.length === entries.length && dates[0] === closes[1][0].slice(0,7));
  return dates;
}

export function validParams(p: Scenario, months: string[]) {
  const range = (n:number,min:number,max:number) => Number.isFinite(n) && n >= min && n <= max;
  return (p.mix === "base" || p.mix === "cross" || p.mix === "custom") &&
    (p.region===undefined || (["fixed","ai","naive"].includes(p.region) && p.mix==="cross" &&
      p.model==="off" && !p.weights && p.frequency==="monthly")) &&
    (p.weights===undefined ? p.mix!=="custom" : validWeights(p.weights)) && ["off","ai","naive"].includes(p.model) &&
    ["prefunded","open"].includes(p.funding) && ["monthly","quarterly"].includes(p.frequency) &&
    (p.liquidityPct===undefined || liquidityLevels.includes(p.liquidityPct)) &&
    months.includes(p.start) && months.includes(p.end) && p.start <= p.end &&
    Number.isInteger(p.capital) && range(p.capital,10000,1000000) &&
    Number.isInteger(p.monthlyContribution) && range(p.monthlyContribution,0,100000) && range(p.commissionBp,0,50) &&
    range(p.slippageBp,0,50) && range(p.minimum,0,20) && range(p.budgetPct,6,16);
}

export type Daily = [day:string, nav:number, cash:number, due:number, ...holdingsAndFlows:number[]];
// Positions are followed by these independent cash-flow columns. Never infer assets from NAV × initial capital.
export const FLOW = 8, INVESTED = 9, EQUITY = 10, PROFIT = 11;
export type Trade = [string, string, number, number, number, number];
type Limit = [symbol:string, unfilled:number, requested:number, cap:number, priorAmount:number|null, priorPrice:number];
type Decision = {date:string; signal:string; estimate_pct:number|null; multiplier:number; targets:number[];
  weights?:number[]; regional_pct?:[number,number]|null; limited?:Limit[];
  pre_cash:number; contribution:number; cash:number; spent:number; blocked:[string,number][]; shortfalls:[string,number][]};
type Episode = {peak:string; end:string; recovered:boolean; depth_pct:number; days:number};
// ACT/365. Contributions are all positive, so future value increases strictly with the rate.
// Solve in log space to allow losses without stepping across -100%.
function moneyReturn(daily: Daily[], capital: number) {
  const end=daily.at(-1)!;
  const days=calendarDays(daily[1][0],end[0]);
  if (days<365) return null;
  if (end[EQUITY]===end[INVESTED]) return 0;
  const flows=[[capital,days/365]];
  for (const row of daily) {
    if (row[FLOW]) flows.push([row[FLOW],calendarDays(row[0],end[0])/365]);
  }
  const future=(x:number) => {
    let amount=0;
    for (const [value,years] of flows) amount+=value*Math.exp(years*x);
    return amount;
  };
  const asset=end[EQUITY];
  let lo=-1,hi=1;
  while (future(lo)>asset && lo>-64) lo*=2;
  while (future(hi)<asset && hi<64) hi*=2;
  if (future(lo)>asset || future(hi)<asset) return null;
  for (let i=0;i<54;i++) {
    const mid=(lo+hi)/2;
    if (future(mid)>asset) hi=mid;
    else lo=mid;
  }
  return 100*Math.expm1((lo+hi)/2);
}

// A repeated economic peak may be one ULP lower when ETF prices are
// summed in a different order. It is still a recovery, not another loss day.
function drawdownAt(value:number, peak:number) {
  const delta=value/peak-1;
  return delta < -8*Number.EPSILON ? delta : 0;
}

function statistics(daily: Daily[], capital: number) {
  const last = daily.at(-1)!;
  const sessions = daily.length - 1;
  const span = calendarDays(daily[0][0],last[0]);
  const years: Record<string,[number,number]> = {};
  const episodes: Episode[] = [];
  let peak = 1, high = daily[0][0], top = high, bottom = high, depth = 0, loss = 0, underwater = 0;
  let recovered: string | null = null;
  let average = 0, m2 = 0, below = 0, gap = 0;
  let worst: string | null = null;
  const close = (end:string, done:boolean) => episodes.push({peak:high,end,recovered:done,depth_pct:depth*100,
    days: calendarDays(high,end)});
  const drawdown: [string,number][] = [[high,0]];
  for (let i=1; i<=sessions; i++) {
    const [day, nav] = daily[i], prev = daily[i-1][1];
    const profit = daily[i][PROFIT];
    if (profit<0) below++;
    if (profit < -gap) { gap=-profit; worst=day; }
    const change = nav/prev - 1, delta = change - average;
    average += delta / i;
    m2 += delta * (change - average);
    const y = day.slice(0,4);
    (years[y] ??= [prev,nav])[1] = nav;
    const dd=drawdownAt(nav,peak);
    if (!dd) {
      if (depth < 0) close(day,true);
      if (loss < 0 && !recovered) recovered = day;
      high = day; peak = Math.max(peak,nav); depth = 0;
    } else {
      underwater++;
      depth = Math.min(depth,dd);
      if (depth < loss) {
        loss = depth; top = high; bottom = day; recovered = null;
      }
    }
    drawdown.push([day,100*dd]);
  }
  if (depth < 0) close(last[0],false);
  const sigma = sessions > 1 ? Math.sqrt(m2/(sessions-1)) : 0;
  const longest = episodes.reduce<Episode|null>((a,b) => !a || b.days>a.days ? b : a,null);
  return {stats: {
    start:daily[1][0], end:last[0], sessions, ending_value:last[EQUITY],
    invested:last[INVESTED], profit:last[PROFIT], contributions:daily.filter(row=>row[FLOW]>0).length,
    prior:daily[0][0], nav:last[1], annual_days:span, xirr_days:calendarDays(daily[1][0],last[0]),
    below_cost_days:below, worst_gap:gap, worst_gap_day:worst, xirr_pct:moneyReturn(daily,capital),
    annual_pct:span>=365 ? 100*(last[1]**(365.2425/span)-1) : null, return_pct:100*(last[1]-1),
    drawdown_pct:100*loss, drawdown_peak:top, drawdown_bottom:bottom, recovered, high_day:high,
    current_drawdown_pct:100*drawdownAt(last[1],peak), underwater_days:calendarDays(high,last[0]),
    underwater_pct:100*underwater/sessions, longest, volatility_pct:sessions>1?sigma*Math.sqrt(252)*100:null,
    sharpe:sigma ? average/sigma*Math.sqrt(252) : null,
    yearly:Object.fromEntries(Object.entries(years).map(([y,[a,b]]) => [y,100*(b/a-1)]))
  }, drawdown, episodes};
}

// Float division at a whole-lot boundary can produce 11.999999999999998.
function lots(x: number) {
  const n = x/100;
  return 100*Math.floor(n+Number.EPSILON*Math.max(1,n)*8);
}

// Quantity is decided at yesterday's close. Today's turnover is only an audit field.
export function capacity(amount:number|null,price:number,limitPct:number) {
  if (amount===null) return 0;
  return lots(amount*limitPct/100/price);
}

export function replayLab(data: LabData, p: Scenario, months: string[]) {
  assert(validParams(p,months));
  const k = months.indexOf(p.start), j = months.indexOf(p.end);
  const start = data.entries[k].index, stop = data.entries[j+1]?.index ?? data.closes.length;
  // Exclude the realization of every forecast from the decision inputs.
  const allocation = mixWeights(p);
  const regions = p.region ? regionalSignals(data) : null;
  const signals = p.model === "off" ? null : modelRows(data,p).map(f => f.forecast_pct === null ? null :
    p.model === "ai" ? f.forecast_pct : f.naive_pct);
  const positions = [0,0,0,0], pnl = [0,0,0,0];
  const pending = new Map<string,number>();
  const prices = data.closes[start-1].slice(1) as number[];
  const rate = p.commissionBp/10000, slip = p.slippageBp/10000;
  let cash = p.capital, equity = cash, income = 0, commission = 0, slippage = 0, turnover = 0, receivable = 0;
  let floorTrades = 0, blocked = 0, shortfalls = 0, noBonds = 0, cashShare = 0, bondShare = 0;
  let stockShare=0;
  let limitedBuys=0, limitedSells=0, missingPrior=0;
  let largest: number | null = null, when: string | null = null, fund: string | null = null;
  let aboveOne = 0, aboveFive = 0, unknown = 0, next = k;
  const daily: Daily[] = [[data.closes[start-1][0],1,cash,0,...positions,0,cash,equity,0]];
  let invested=p.capital, shares=p.capital;
  // Link each fund's P&L per portfolio unit between cash flows. The five effects sum to TWR.
  const effects=[0,0,0,0,0], priorProfit=[0,0,0,0,0];
  const link=()=>{
    const current=[...pnl,-commission-slippage];
    for (let t=0;t<current.length;t++) {
      effects[t]+=100*(current[t]-priorProfit[t])/shares;
      priorProfit[t]=current[t];
    }
  };
  const trades: Trade[] = [], decisions: Decision[] = [], participation: (number|null)[] = [];
  for (let i=start; i<stop; i++) {
    const row = data.closes[i], day = row[0], prior = data.closes[i-1][0];
    const entry = data.entries[next];
    const contribution = i!==start && i===entry?.index ? p.monthlyContribution : 0;
    if (contribution) {
      link();
      shares+=contribution/(equity/shares);
      invested+=contribution; cash+=contribution; equity+=contribution;
    }
    const before = cash;
    if (day === data.split) { positions[1] *= 2; prices[1] /= 2; }
    for (const [id, per, due] of data.dividends[day] ?? []) {
      const value = Math.round(positions[id]*per*100)/100;
      pending.set(due,(pending.get(due)??0)+value);
      income += value;
      receivable += value;
      pnl[id] += value;
    }
    if (pending.size) {
      for (const [due,value] of pending) if (day>=due) {
        cash += value; receivable -= value; pending.delete(due);
      }
      if (!pending.size) receivable=0;
    }
    if (entry && i === entry.index) {
      const region = regions?.[next];
      const estimate = signals ? signals[next] : null;
      next++;
      if (i === start || p.frequency === "monthly" || (Number(day.slice(5,7))-1)%3===0) {
        const scale = estimate && estimate>0 ? Math.min(1,p.budgetPct/estimate) : 1;
        const targetWeights=region&&p.region?region[p.region]:allocation;
        const targets = targetWeights.map((w,id) => lots(equity*w*scale/100/prices[id]));
        const changes = targets.map((n,id) => n-positions[id]);
        const d: Decision = {date:day,signal:prior,estimate_pct:estimate,multiplier:scale,targets,pre_cash:before-contribution,contribution,
          cash:0,spent:0,blocked:[],shortfalls:[]};
        if (p.liquidityPct) d.limited=[];
        if (region && p.region) {
          d.weights=targetWeights;
          d.regional_pct=pairRisk(region,p.region);
        }
        // Always sell first. The conservative variant still excludes both sale proceeds and
        // distributions received today from the pool available to finance purchases.
        for (const side of [-1,1]) for (const id of ids) {
          let units = changes[id];
          if (units*side<=0) continue;
          if (!entry.eligible[id]) { blocked++; d.blocked.push([symbols[id],units]); continue; }
          if (p.liquidityPct) {
            const priorAmount=entry.prior_amount?.[id]??null;
            const cap=capacity(priorAmount,prices[id],p.liquidityPct);
            if (priorAmount===null) missingPrior++;
            if (Math.abs(units)>cap) {
              if (units>0) limitedBuys++;
              else limitedSells++;
              d.limited!.push([symbols[id],units-side*cap,units,cap,priorAmount,prices[id]]);
              units=side*cap;
              if (!units) continue;
            }
          }
          const opening = entry.open[id], fill = opening*(1+side*slip);
          if (units>0) {
            const requested=units;
            const available = p.funding === "open" ? cash : before-d.spent;
            const budget = Math.max(0, Math.min(available-p.minimum, available/(1+rate)));
            units = Math.min(units,lots(budget/fill));
            if (units<requested) { d.shortfalls.push([symbols[id],requested-units]); shortfalls++; }
            if (!units) continue;
          }
          const gross = Math.abs(units)*fill, fee = Math.max(p.minimum,gross*rate);
          if (gross*rate < p.minimum) floorTrades++;
          if (units>0) d.spent += gross+fee;
          cash -= units*fill+fee;
          if (Math.abs(cash)<1e-7) cash=0;
          positions[id] += units;
          assert(cash>=0 && positions[id]>=0 && units%100===0);
          const friction = Math.abs(units)*opening*slip;
          commission += fee; slippage += friction; turnover += gross;
          // The close-to-close P&L below uses post-trade holdings. Remove the part of
          // today's overnight move earned by the units that were only purchased at the open.
          pnl[id] -= units*(opening-prices[id]);
          trades.push([day,symbols[id],units,opening,fill,fee]);
          const amount = entry.amount[id];
          const ratio = amount ? Math.abs(units)*opening*100/amount : null;
          participation.push(ratio);
          if (ratio===null) unknown++;
          else {
            if (ratio>1) aboveOne++;
            if (ratio>5) aboveFive++;
            if (largest===null || ratio>largest) { largest=ratio; when=day; fund=symbols[id]; }
          }
        }
        assert(p.funding==="open" || d.spent<=before+1e-7);
        d.cash=cash; decisions.push(d);
      }
    }
    equity = cash+receivable;
    for (let id=0; id<4; id++) {
      const close = row[id+1] as number|null;
      if (close!==null) {
        pnl[id] += positions[id]*(close-prices[id]);
        prices[id]=close;
      }
      equity += positions[id]*prices[id];
    }
    assert(equity>0 && Math.abs(invested+pnl[0]+pnl[1]+pnl[2]+pnl[3]-commission-slippage-equity)<0.0001);
    // This is the hottest allocation in a replay. Write the four existing
    // holding columns directly, without iterating and resizing every row.
    daily.push([day,equity/shares,cash,receivable,positions[0],positions[1],positions[2],positions[3],
      contribution,invested,equity,equity-invested]);
    cashShare += cash/equity; bondShare += positions[3]*prices[3]/equity;
    if (p.region) stockShare+=(positions[0]*prices[0]+positions[1]*prices[1])/equity;
    if (!positions[3]) noBonds++;
  }
  const {stats,drawdown,episodes} = statistics(daily,p.capital);
  link();
  assert(Math.abs(effects.reduce((sum,x)=>sum+x,0)-stats.return_pct)<1e-6);
  return {params:p,daily,trades,participation,decisions,drawdown,episodes,pnl,effects,stats:{
    ...stats,cash,receivable,positions:Object.fromEntries(ids.filter(i=>positions[i]).map(i=>[symbols[i],positions[i]])),
    ...(p.region?{stock_pct:stockShare*100/stats.sessions,cost:commission+slippage}:{}),
    ...(p.liquidityPct?{liquidity_shortfalls:limitedBuys+limitedSells,limited_buys:limitedBuys,
      limited_sells:limitedSells,missing_prior:missingPrior}:{}),
    trades:trades.length,decisions:decisions.length,commission,slippage,dividends:income,traded_amount:turnover,
    cash_pct:100*cashShare/stats.sessions,bond_pct:100*bondShare/stats.sessions,no_bonds:noBonds,
    blocked,cash_shortfalls:shortfalls,floor_trades:floorTrades,scaled_count:decisions.filter(d=>d.multiplier<1).length,
    used_same_day_cash:decisions.filter(d=>d.spent>d.pre_cash+d.contribution+1e-7).length,
    participation_pct:largest,day:when,fund,above_one:aboveOne,above_five:aboveFive,unknown,
  }};
}

export type LabRun = ReturnType<typeof replayLab>;

// Options belong to exactly one immutable set of prices and parameters.
// The visible pair, the full table and exports share the same calculation.
export function labOption(data: LabData, params: Scenario, months: string[]) {
  let result: LabRun | undefined;
  return { params, read: () => result ??= replayLab(data, params, months) };
}
export type LabOption = ReturnType<typeof labOption>;

// Windows cut from the same account preserve cash, dividends and actual lot sizes.
// Exclude the trailing month unless a subsequent month confirms its final trading day.
export function holdingWindows(run:LabRun, data:LabData, length:number) {
  const offset = data.entries.find(e=>data.closes[e.index][0]===run.stats.start)!.index;
  const rows = [];
  const starts = data.entries.filter(e=>e.index>=offset&&e.index<=offset+run.stats.sessions);
  for (let m=0;m+length<starts.length;m++) {
    const a=starts[m].index-offset, b=starts[m+length].index-offset;
    const prior=run.daily[a], end=run.daily[b];
    let peak=prior[1],dd=0;
    for (let i=a+1;i<=b;i++) {
      const value=run.daily[i][1];
      peak=Math.max(peak,value);
      dd=Math.min(dd,drawdownAt(value,peak));
    }
    const factor=end[1]/prior[1];
    rows.push({start:run.daily[a+1][0],end:end[0],cumulative:100*(factor-1),
      annual:100*(Math.pow(factor,365.2425/calendarDays(prior[0],end[0]))-1),drawdown:100*dd});
  }
  return rows;
}
