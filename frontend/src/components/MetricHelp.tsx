"use client";

import { useRef, useState, type ReactNode } from "react";
import { ChartLine, CircleHelp } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverDescription, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { number, percent, type Result } from "@/lib/investing";

function Explain({ label, title, description, children, inspect }: {
  label: string;
  title: string;
  description: string;
  children: ReactNode;
  inspect?: () => void;
}) {
  const [open, show] = useState(false);
  const moved = useRef(false);
  return <Popover open={open} onOpenChange={next=>{ if (next) moved.current = false; show(next); }}>
    <PopoverTrigger className="metric-trigger" aria-label={label + "怎么算"}>
      {label}<CircleHelp aria-hidden/>
    </PopoverTrigger>
    <PopoverContent className="metric-detail" sideOffset={6} finalFocus={()=>!moved.current}>
      <PopoverTitle>{title}</PopoverTitle>
      <PopoverDescription>{description}</PopoverDescription>
      <p>{children}</p>
      {inspect && <Button className="metric-plot" variant="outline" onClick={()=>{
        moved.current = true;
        show(false);
        inspect();
      }}><ChartLine/>在图上看回撤</Button>}
    </PopoverContent>
  </Popover>;
}

type YieldStats = Pick<Result, "start" | "end" | "return_pct"> & { annual_pct: number | null };
export function YieldHelp({ stats: s, deposits = false }: { stats: YieldStats; deposits?: boolean }) {
  const annual = s.annual_pct !== null;
  return <Explain label={annual ? "扣费年化" : "累计收益"}
    title={annual ? "换算成每年，收益是多少？" : "这段时间收益是多少？"}
    description={s.start + " 至 " + s.end + "，扣除交易成本后，组合净值累计变化 " + percent(s.return_pct) + "。"}>
    {annual ? "按实际天数折算，复合年收益率为 " + percent(s.annual_pct) + "。各年的实际涨跌会不同。"
      : "本段不足一年，只显示累计收益。"}
    {deposits && "追加本金不算收益。要考虑每笔投入的时间，请看下方的资金加权年化。"}
  </Explain>;
}

export type LossStats = Pick<Result, "drawdown_peak" | "drawdown_bottom" | "drawdown_pct" | "recovered" | "end">;
export function LossHelp({ stats: s, inspect }: { stats: LossStats; inspect?: () => void }) {
  const loss = Math.abs(s.drawdown_pct);
  return <Explain label="最大回撤" title="从高点跌下来，最多跌了多少？" inspect={loss ? inspect : undefined}
    description={loss ? s.drawdown_peak + " 至 " + s.drawdown_bottom + "，组合净值从前高下跌了 " +
      (loss < .01 ? "不到 0.01" : number(loss)) + "%。" : "这段时间，组合收盘净值没有从前高回落。"}>
    {loss > 0 && (s.recovered ? "净值在 " + s.recovered + " 回到这一高点。" : "截至 " + s.end + "，净值仍未回到这一高点。")}
    回撤以每天的收盘净值计算，盘中跌幅可能更大。
  </Explain>;
}
