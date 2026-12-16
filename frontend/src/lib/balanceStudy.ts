// Display-only arithmetic over normalized, after-cost portfolio NAVs.
// This module has no access to the live Lab, individual fund prices or saved books.
export const scenarios = {
  A: { name: "股债金均衡", against: "B" },
  B: { name: "跨市场分散", against: "A" },
  C: { name: "纳指 10%", against: "B" },
  D: { name: "纳指与恒生", against: "C" },
  E: { name: "纳指 5%", against: "B" },
  F: { name: "恒生 5%", against: "B" },
  G: { name: "减金增债", against: "C" },
} as const;

export type Plan = keyof typeof scenarios;
export type Chart = "nav" | "dd";
export const plans = Object.keys(scenarios) as Plan[];

// Links on the research page must not pull the daily NAV snapshot into the workspace shell.
export const balancePath = "/lab/balance";
export const balanceThrough = "2026-12-14";
export const balanceTopics = (["C", "F", "G"] as const).map(plan => {
  const { name, against: vs } = scenarios[plan];
  const view: Chart = plan === "G" ? "dd" : "nav";
  return {
    name,
    description: name + " 与" + scenarios[vs].name + (view === "dd" ? "：对比回撤" : "：对比净值"),
    href: balancePath + "?" + new URLSearchParams({ plan, vs, view }),
  };
});

export function selection(params: Pick<URLSearchParams, "get">) {
  const get = (key: string) => plans.find(id => id === params.get(key));
  const plan = get("plan") ?? "B";
  const vs = get("vs");
  const view: Chart = params.get("view") === "dd" ? "dd" : "nav";
  return { plan, vs: vs && vs !== plan ? vs : scenarios[plan].against, view };
}

export function summarize(dates: string[], nav: number[], capital: number) {
  const last = nav.length - 1;
  const days = (Date.parse(dates[last]) - Date.parse(dates[0])) / 86_400_000;
  // First observation is the pre-entry close. No flows or rebasing within this study.
  let high = 0, peak = 0, trough = 0, worst = 0;
  let mean = 0, deviations = 0;
  const dd = nav.map((value, i) => {
    if (value >= nav[high]) high = i;
    const loss = (value / nav[high] - 1) * 100;
    if (loss < worst) {
      worst = loss;
      peak = high;
      trough = i;
    }
    if (i) {
      const change = value / nav[i - 1] - 1;
      const diff = change - mean;
      mean += diff / i;
      deviations += diff * (change - mean);
    }
    return loss;
  });
  return {
    annual: (Math.pow(nav[last] / nav[0], 365.2425 / days) - 1) * 100,
    ending: capital * nav[last] / nav[0],
    volatility: Math.sqrt(252 * deviations / (last - 1)) * 100,
    worst, peak, trough, nav, dd,
  };
}
