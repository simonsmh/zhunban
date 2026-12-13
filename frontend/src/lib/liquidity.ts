import { capacity, symbols, type LabData, type LabRun } from "./lab";

// Build only for an export, not for every rolling account. A rejected order is still a row.
export function orders(data:LabData, run:LabRun) {
  const entries=new Map(data.entries.map(e=>[data.closes[e.index][0],e]));
  const days=new Map(run.daily.map((row,i)=>[row[0],i]));
  const fills=new Map(run.trades.map((t,i)=>[t[0]+t[1],i]));
  const pct=run.params.liquidityPct??0;
  return run.decisions.flatMap(d=>{
    const e=entries.get(d.date)!;
    const prev=run.daily[days.get(d.date)!-1];
    if (prev[0]!==d.signal || data.closes[e.index-1][0]!==d.signal) throw Error("调仓前收日不匹配");
    return symbols.flatMap((symbol,i)=>{
      const split=d.date===data.split && i===1 ? 2 : 1;
      const requested=d.targets[i]-Number(prev[4+i])*split;
      if (!requested) return [];
      const price=Number(data.closes[e.index-1][i+1])/split;
      const before=e.prior_amount?.[i]??null;
      const blocked=d.blocked.find(t=>t[0]===symbol)?.[1]??0;
      const cap=pct&&!blocked?capacity(before,price,pct):null;
      const limited=d.limited?.find(t=>t[0]===symbol)?.[1]??0;
      const cash=d.shortfalls.find(t=>t[0]===symbol)?.[1]??0;
      const idx=fills.get(d.date+symbol);
      const filled=idx===undefined?0:run.trades[idx][2];
      if (requested!==blocked+limited+cash+filled || (cap!==null && Math.abs(filled)>cap)) {
        throw Error("成交与未成交份额合计不符");
      }
      return [{date:d.date,signal:d.signal,symbol,requested,before,price,cap,blocked,limited,cash,filled,
        amount:e.amount[i],participation:idx===undefined?null:run.participation[idx]}];
    }).sort((a,b)=>Number(a.requested>0)-Number(b.requested>0));
  });
}
