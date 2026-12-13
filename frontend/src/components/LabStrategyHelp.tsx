"use client";

import { useSyncExternalStore } from "react";
import { CircleHelp } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Popover, PopoverContent, PopoverDescription, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { number } from "@/lib/investing";
import { funds, methods, mixWeights, type LabRun } from "@/lib/lab";
import { regionLabels } from "@/lib/regions";

// Read the selected order's stored inputs. A quarterly simulation, for
// example, did not trade on the most recent monthly forecast.
function Explanation({ run, compact = false }: { run: LabRun; compact?: boolean }) {
  const Title = compact ? DialogTitle : PopoverTitle;
  const Description = compact ? DialogDescription : PopoverDescription;
  const p = run.params;
  const { date, multiplier, estimate_pct: estimate, regional_pct: risks, weights } = run.decisions.at(-1)!;
  const target = (weights ?? mixWeights(p)).map((weight, i) => {
    const share = weight * multiplier;
    return share > 0 ? funds[i] + " " + number(share, Number.isInteger(share) ? 0 : 2) + "%" : "";
  }).filter(Boolean).join("、");
  const budget = number(p.budgetPct, p.budgetPct % 1 ? 1 : 0) + "%";
  const active = p.region ?? p.model;
  const rules = p.region ? [
    ["fixed", "两地均分", "沪深300 和标普500 各占 20%。"],
    ["ai", "AI 分配", "模型估计下月波动，波动较小的一方分得更多。"],
    ["naive", "近月分配", "用上月实际波动，按相同规则分配。"],
  ] : [
    ["off", "固定仓位", "每次调仓都回到原定配比。"],
    ["ai", "AI 控仓", "模型估计下月波动，超过 " + budget + " 时按比例减仓。"],
    ["naive", "近月控仓", "用上月实际波动，按相同规则减仓。"],
  ];
  return <>
    <Title>{p.region ? "40% 股票仓位怎么分？" : "每次调仓投多少？"}</Title>
    <Description>{p.region ? "仅在沪深300 和标普500 之间调整，各占账户的 10% 至 30%。"
      : "AI 和近月控仓参考年化波动率。AI 不预测涨跌，实际亏损也可能超过波动目标。"}</Description>
    <dl>{rules.map(([id, name, desc]) => <div key={id} aria-current={active === id || undefined}>
      <dt>{name}</dt><dd>{desc}</dd>
    </div>)}</dl>
    <div className="strategy-example">
      <b>{date} · {p.region ? regionLabels[p.region] : methods[p.model]}</b>
      {p.region ? p.region !== "fixed" && <p>{risks ? "两地年化波动分别为 " + number(risks[0]) + "% 和 " +
        number(risks[1]) + "%，按波动的倒数分配，取整到 1 个百分点。" : "历史数据不足，暂时均分。"}</p> :
        p.model !== "off" && <p>{estimate === null ? "历史数据不足，沿用固定仓位。" :
          multiplier < 1 ? "目标 " + budget + " 除以估计波动 " + number(estimate) + "%，计划投入 " +
            number(multiplier * 100) + "%，留 " + number(100 - multiplier * 100) + "% 现金。" :
            "估计波动 " + number(estimate) + "% 未超过目标 " + budget + "，维持原配比。"}</p>}
      <p>模拟目标为{target}。实际成交受现金和整手限制。</p>
    </div>
  </>;
}

// On short screens neither side of the trigger has room for the example.
const shortViewport = typeof window === "undefined" ? null :
  window.matchMedia("(max-height: 760px) and (max-width: 760px), (max-height: 580px)");
function subscribe(refresh: () => void) {
  shortViewport?.addEventListener("change", refresh);
  return () => shortViewport?.removeEventListener("change", refresh);
}
const isShort = () => shortViewport?.matches ?? false;
const server = () => false;

export default function StrategyHelp({ run }: { run: LabRun }) {
  const compact = useSyncExternalStore(subscribe, isShort, server);
  const label = run.params.region ? "两地分配怎么算" : "控仓方式怎么算";
  if (compact) return <Dialog>
    <DialogTrigger className="strategy-help" aria-label={label}><CircleHelp aria-hidden/></DialogTrigger>
    <DialogContent className="strategy-info">
      <Explanation run={run} compact/>
    </DialogContent>
  </Dialog>;
  return <Popover>
    <PopoverTrigger className="strategy-help" aria-label={label}>
      <CircleHelp aria-hidden/>
    </PopoverTrigger>
    <PopoverContent className="metric-detail strategy-info" align="end" sideOffset={6}>
      <Explanation run={run}/>
    </PopoverContent>
  </Popover>;
}
