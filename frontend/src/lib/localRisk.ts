import type { Forecast, LabData } from "./lab";

// The training rule is shared with backend/app/engine/risk_model.py. A new
// protocol must be reviewed before fitting new portfolios in this browser.
export const PROTOCOL = "d48bd9e0bd63217c30bcedf0b1f30650b6ecf28d112eff7a951cc8827f6b95d4";
type Month = { start:string; end:string; features:number[]; realized:number };
const memo = new WeakMap<LabData,Map<string,Forecast[]>>();
const sum = (xs:number[]) => xs.reduce((s,v)=>s+v,0);
const mean = (xs:number[]) => sum(xs)/xs.length;
const round = (x:number) => Number(x.toFixed(8));
function dot(x:number[], y:number[], n=x.length) {
  let total=0;
  for (let i=0;i<n;i++) total+=x[i]*y[i];
  return total;
}
function vol(daily:number[]) {
  const mu=mean(daily);
  return Math.sqrt(daily.reduce((s,v)=>s+(v-mu)**2,0)/(daily.length-1))*Math.sqrt(252)*100;
}

// Standardize each feature with its training population standard deviation.
// Only the four slopes are penalized. Cholesky avoids a matrix inverse.
function ridge(train:Month[], current:number[], penalty:number) {
  const n=train.length, size=current.length;
  const columns=current.map((_,i)=>train.map(r=>r.features[i]));
  const means=columns.map(mean);
  const scales=columns.map((col,i)=>Math.sqrt(mean(col.map(x=>(x-means[i])**2))));
  const z=columns.map((col,i)=>col.map(x=>scales[i]?(x-means[i])/scales[i]:0));
  const intercept=mean(train.map(r=>r.realized));
  const y=train.map(r=>r.realized-intercept);
  const lower:number[][]=[], forward:number[]=[], slopes:number[]=[];
  for (let i=0;i<size;i++) {
    lower.push([]);
    for (let j=0;j<=i;j++) {
      const entry=dot(z[i],z[j])-dot(lower[i],lower[j],j);
      lower[i][j]=i===j?Math.sqrt(entry+n*penalty):entry/lower[j][j];
    }
    forward[i]=(dot(z[i],y)-dot(lower[i],forward,i))/lower[i][i];
  }
  for (let i=size-1;i>=0;i--) {
    let rest=0;
    for (let j=i+1;j<size;j++) rest+=lower[j][i]*slopes[j];
    slopes[i]=(forward[i]-rest)/lower[i][i];
  }
  const contributions=slopes.map((b,i)=>scales[i]?b*(current[i]-means[i])/scales[i]:0);
  return {intercept_pct:round(intercept),contributions_pp:contributions.map(round),
    forecast_pct:round(Math.max(0,intercept+sum(contributions)))};
}

// The risk proxy uses the same weights every day. Trading frictions, cash and
// rounding to whole lots belong to the account, never to the training series.
function walk(data:LabData, weights:number[]) {
  const {risk,closes}=data;
  const history:number[]=[], records:Forecast[]=[], train:Month[]=[];
  const last=closes[0].slice(1) as number[];
  let features:number[]|null=null, monthStart=0;
  for (let i=1;i<closes.length;i++) {
    const day=closes[i][0], prior=closes[i-1][0];
    if (day.slice(0,7)!==prior.slice(0,7)) {
      const prev=records.at(-1);
      const realized=prev?vol(history.slice(monthStart)):null;
      if (prev && realized!==null) {
        prev.realized_pct=round(realized);
        if (features) {
          train.push({start:prev.date,end:prior,features,realized});
          if (train.length>risk.window) train.shift();
        }
      }
      monthStart=history.length;
      features=history.length>=126 && realized!==null?
        [vol(history.slice(-5)),realized,vol(history.slice(-63)),vol(history.slice(-126))]:null;
      const fit=features && train.length>=risk.min_train?ridge(train,features,risk.penalty):null;
      records.push({date:day,signal:prior,train_count:train.length,train_start:train[0]?.start??null,
        train_end:train.at(-1)?.end??null,naive_pct:realized===null?null:round(realized),realized_pct:null,
        forecast_pct:fit?.forecast_pct??null,intercept_pct:fit?.intercept_pct??null,
        contributions_pp:fit?.contributions_pp??null});
    }
    // Append the target day's return *after* issuing that month's prediction.
    let change=0;
    const payouts=data.dividends[day];
    for (let j=0;j<4;j++) {
      if (j===1 && day===data.split) { last[j]/=2; continue; }
      const close=closes[i][j+1] as number;
      const dividend=payouts?.find(([id])=>id===j)?.[1]??0;
      const r=(close+dividend)/last[j]-1;
      if (!(Math.abs(r)<.25)) throw Error("行情跳变，暂停计算自定组合");
      change+=weights[j]/100*r;
      last[j]=close;
    }
    history.push(change);
  }
  return records;
}

export function localRisk(data:LabData, weights:number[]) {
  if (data.risk.protocol!==PROTOCOL) throw Error("预测规则版本不符");
  let cache=memo.get(data);
  if (!cache) { cache=new Map(); memo.set(data,cache); }
  const key=weights.join(",");
  const found=cache.get(key);
  if (found) return found;
  const rows=walk(data,weights);
  // All rolling accounts can reuse a forecast, without retaining an unbounded
  // history of edits or ever sending those edits to the server.
  if (cache.size>=6) cache.delete(cache.keys().next().value!);
  cache.set(key,rows);
  return rows;
}
