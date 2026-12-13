import type {LabData} from "./lab";
import {localRisk} from "./localRisk";

export type Region = "fixed"|"ai"|"naive";
export const regionLabels = {fixed:"两地均分",ai:"AI 分配",naive:"近月分配"} as const;
export const REGION_PROTOCOL = "55a2c95f7f91da95d245e32839861cb49c78f751cb7d333e854815eb1dcdebea";
export type RegionalSignal = {
  date:string; signal:string; active:boolean; fixed:number[]; ai:number[]; naive:number[];
  ai_pct:[number,number]|null; naive_pct:[number,number]|null;
};
const cache=new WeakMap<LabData,RegionalSignal[]>();

// The stock sleeve stays at 40%. Inverse-volatility splits give the less volatile
// fund more weight. Use 8-decimal fixed point before rounding half up to 1pp.
function split(risk:[number,number]|null) {
  const [cn,us]=risk?risk.map(n=>Math.round(n*1e8)):[0,0];
  const share=cn+us>0?Math.floor((80*us+cn+us)/(2*(cn+us))):20;
  const domestic=Math.min(30,Math.max(10,share));
  return [domestic,40-domestic,30,30];
}

export function regionalSignals(data:LabData) {
  const saved=cache.get(data);
  if (saved) return saved;
  const domestic=localRisk(data,[100,0,0,0]);
  const overseas=localRisk(data,[0,100,0,0]);
  const rows=domestic.map((a,i):RegionalSignal=>{
    const b=overseas[i];
    if (a.date!==b.date || a.signal!==b.signal || a.signal>=a.date) throw Error("两地预测月份未对齐");
    // No realized values enter the decision. The comparison gets the same warm-up.
    const active=a.forecast_pct!==null&&b.forecast_pct!==null;
    const ai_pct:[number,number]|null=active?[a.forecast_pct!,b.forecast_pct!]:null;
    const naive_pct:[number,number]|null=active?[a.naive_pct!,b.naive_pct!]:null;
    return {date:a.date,signal:a.signal,active,ai_pct,naive_pct,fixed:split(null),ai:split(ai_pct),naive:split(naive_pct)};
  });
  cache.set(data,rows);
  return rows;
}

export function pairRisk(row:RegionalSignal, rule:Region) {
  return rule==="fixed"?null:rule==="ai"?row.ai_pct:row.naive_pct;
}
