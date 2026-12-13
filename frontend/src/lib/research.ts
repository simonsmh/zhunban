import type { Period, Point, Report, Research, Result, Rule } from "./investing";

export const researchURL = "/api/research?view=screen";
type WireRun = Omit<Result, "curve" | "executions"> & {
  nav_delta_e7: number[];
  recent_executions: Result["executions"];
};
type WirePeriod = Omit<Report["periods"][Period], "runs"> & {
  days: string[];
  runs: Record<Rule, WireRun>;
};

type WireReport = Omit<Report, "periods"> & { periods: Record<Period, WirePeriod> };
export type IncomingResearch = Omit<Research, "report"> & { report: Report | WireReport | null };

function compact(report: Report | WireReport): report is WireReport {
  return "days" in report.periods.full;
}

// Expand the compact representation once, before it enters the in-memory resource store.
export function readResearch(data: IncomingResearch): Research {
  const { report } = data;
  if (!report || !compact(report)) return { ...data, report };
  const periods = {} as Report["periods"];
  for (const [id, block] of Object.entries(report.periods)) {
    const { days, runs, ...comparison } = block;
    const decoded = {} as Record<Rule, Result>;
    for (const [rule, run] of Object.entries(runs)) {
      const { nav_delta_e7, recent_executions, ...metrics } = run;
      if (nav_delta_e7.length !== days.length || days.length !== metrics.sessions + 1) {
        throw new Error("净值与交易日数量不一致");
      }
      let nav = 0;
      const curve = days.map((day, i): Point => {
        nav += nav_delta_e7[i];
        if (!Number.isSafeInteger(nav) || nav <= 0) throw new Error("净值超出有效范围");
        return [day, nav / 10_000_000];
      });
      decoded[rule as Rule] = { ...metrics, curve, executions: recent_executions };
    }
    periods[id as Period] = { ...comparison, runs: decoded };
  }
  return { ...data, report: { ...report, periods } };
}
