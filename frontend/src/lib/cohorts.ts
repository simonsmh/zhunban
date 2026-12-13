import { replayLab, type LabData, type LabRun, type Scenario } from "./lab";
import type { Region } from "./regions";

function extract(s:LabRun["stats"]) {
  if (s.xirr_pct===null || s.annual_pct===null) throw Error("持有期不足");
  return {
    start:s.start, end:s.end, invested:s.invested, profit:s.profit, xirr:s.xirr_pct, twr:s.annual_pct,
    drawdown:s.drawdown_pct, participation:s.participation_pct, above_five:s.above_five, unknown:s.unknown,
    limited:s.liquidity_shortfalls, missingPrior:s.missing_prior,
  };
}
export type Cohort = {
  start:string; end:string; independent:boolean;
  current:ReturnType<typeof extract>; reference:ReturnType<typeof extract>; diff:number;
  third?:ReturnType<typeof extract> & {region:Region};
};

// Nowhere in a partial month can we know its final close. Wait for the following month.
// Compare each new account with exactly the same funding schedule and dates.
export function* rebuild(data:LabData, months:string[], p:Scenario, ref:Scenario, duration:36|60):Generator<Cohort> {
  const first=months.indexOf(p.start), stop=Math.min(months.length-1,months.indexOf(p.end)+1);
  for (let i=first;i+duration<=stop;i++) {
    const start=months[i], end=months[i+duration-1];
    const current=extract(replayLab(data,{...p,start,end},months).stats);
    const reference=extract(replayLab(data,{...p,mix:ref.mix,model:ref.model,weights:ref.weights,region:ref.region,start,end},months).stats);
    if (current.invested!==reference.invested || current.start!==reference.start || current.end!==reference.end) {
      throw Error("同起点账本未对齐");
    }
    const rest=p.region && ref.region?(["ai","fixed","naive"] as const).find(rule=>rule!==p.region&&rule!==ref.region):undefined;
    const third=rest?{...extract(replayLab(data,{...p,start,end,region:rest},months).stats),region:rest}:undefined;
    yield {start,end,independent:(i-first)%duration===0,current,reference,third,diff:current.xirr-reference.xirr};
  }
}

function better(a:Cohort["current"],b:Cohort["reference"]) {
  return a.xirr>b.xirr+1e-9 && a.twr>b.twr+1e-9 && a.drawdown>=b.drawdown-1e-9;
}

export function beatsBoth({current,reference,third}:Cohort) {
  return Boolean(third && better(current,reference) && better(current,third));
}

export function describe(rows:Cohort[]) {
  const scores=rows.map(r=>r.current.xirr).sort((a,b)=>a-b);
  const median=(scores[Math.floor((scores.length-1)/2)]+scores[Math.floor(scores.length/2)])/2;
  const own=rows.filter(c=>c.independent);
  const lead=(c:Cohort)=>c.diff>1e-9;
  const wins=rows.filter(lead);
  const jointly=wins.filter(r=>better(r.current,r.reference));
  return {
    median, losses:rows.filter(r=>r.current.profit<0).length, wins:wins.length, joint:jointly.length,
    both:rows.filter(beatsBoth).length, againstThird:rows.filter(r=>r.third&&better(r.current,r.third)).length,
    low:rows.reduce((a,r,i)=>r.current.xirr<rows[a].current.xirr?i:a,0),
    lag:rows.reduce((a,r,i)=>r.diff<rows[a].diff?i:a,0),
    max:Math.max(.01,...rows.map(r=>Math.abs(r.diff))),
    independent:own.length, independentWins:own.filter(lead).length,
    highParticipation:rows.filter(r=>r.current.above_five>0||r.reference.above_five>0||r.third?.above_five).length,
    missing:rows.filter(r=>r.current.unknown>0||r.reference.unknown>0||r.third?.unknown).length,
  };
}
